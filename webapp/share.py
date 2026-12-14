"""
内网共享：配置、口令与访问控制
==============================
网页版默认只监听 127.0.0.1（本机自用）。要让同网段的同事访问，需要切到
"内网共享"模式：绑定 0.0.0.0，并决定谁能进来。

两类放行方式，同时生效：

* **IP 白名单**（推荐）：填 `192.168.1.0/24` 或单个 `192.168.1.23`。
  命中的来源免密，同事打开就能用，不用记密码。
* **访问口令**：白名单之外的来源需要输入口令，校验通过后发一个短期
  token，前端存起来随请求带上。

口令只存 PBKDF2 加盐哈希，不落明文。配置写在 `config/webapp.json`，
与桌面端的 `settings.json` 分开，避免互相干扰。

本模块只用标准库，无第三方依赖。
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
from typing import Dict, List, Optional

from webapp import workspace as ws

CONFIG_PATH = ws.CONFIG_DIR / "webapp.json"

DEFAULT_PORT = 8765
TOKEN_TTL = 12 * 3600          # token 有效期：12 小时
PBKDF2_ROUNDS = 120_000

DEFAULT_CONFIG = {
    "share_mode": False,            # False = 仅本机；True = 局域网可访问
    "port": DEFAULT_PORT,
    "password_hash": "",
    "salt": "",
    "whitelist": [],                # ["192.168.1.0/24", "10.0.0.5"]
    "allow_remote_host_actions": False,   # 是否允许远程触发"打开/打印"
}

_lock = threading.RLock()
_cache: Optional[Dict] = None
# 每次 save() 递增：监听循环据此发现「共享开关/端口」变了，立即重新绑定，无需重启进程
_generation = 0

# 运行态：当前服务实际监听的地址与端口（由 server.ListenerManager 写入）
_runtime_lock = threading.RLock()
_runtime_cond = threading.Condition(_runtime_lock)
_runtime: Dict = {"managed": False, "host": "", "port": 0, "error": ""}

# 启动期端口覆盖：(配置里的端口, 实际改用端口)。
# 场景：默认端口被上一版旧服务占着，start.py 自动换一个端口启动新版，
# 此时配置里还写着旧端口；在用户主动改端口前，按实际端口对外展示与热切换。
_port_override: Optional[tuple] = None


def set_port_override(config_port: int, actual_port: int) -> None:
    """登记“配置端口 → 实际端口”的启动期覆盖（仅供 start.py 在旧版占端口时使用）。"""
    global _port_override
    with _lock:
        try:
            _port_override = (int(config_port), int(actual_port))
        except (TypeError, ValueError):
            _port_override = None


def clear_port_override() -> None:
    global _port_override
    with _lock:
        _port_override = None


def port_for_config(cfg_port) -> int:
    """配置端口换算成实际应监听端口（考虑启动期覆盖）。"""
    with _lock:
        override = _port_override
    try:
        p = int(cfg_port)
    except (TypeError, ValueError):
        p = DEFAULT_PORT
    if override and override[0] == p:
        return override[1]
    return p


# ---------------------------------------------------------------- 配置读写

def load() -> Dict:
    """读取共享配置；文件不存在或损坏时返回默认值。"""
    global _cache
    with _lock:
        if _cache is not None:
            return dict(_cache)
        data = dict(DEFAULT_CONFIG)
        try:
            if CONFIG_PATH.is_file():
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in DEFAULT_CONFIG:
                        if key in raw:
                            data[key] = raw[key]
        except (OSError, ValueError):
            pass
        data["whitelist"] = _clean_whitelist(data.get("whitelist"))
        try:
            data["port"] = int(data.get("port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            data["port"] = DEFAULT_PORT
        _cache = data
        return dict(data)


def save(updates: Dict) -> Dict:
    """合并写入配置，返回最新配置。"""
    global _cache, _generation
    with _lock:
        data = load()
        for key, value in (updates or {}).items():
            if key in DEFAULT_CONFIG:
                data[key] = value
        data["whitelist"] = _clean_whitelist(data.get("whitelist"))
        try:
            data["port"] = int(data.get("port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            data["port"] = DEFAULT_PORT
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
        _cache = data
        _generation += 1
        return dict(data)


def generation() -> int:
    """配置代次：监听循环轮询它判断是否需要热切换绑定。"""
    with _lock:
        return _generation


def desired_binding() -> tuple:
    """按当前配置算出应当监听的 (host, port)。

    DOCELL_PORT / FILL_PORT 环境变量一旦设置就固定端口（便于并行实例与测试），
    此时界面改端口只保存配置、不切换实际监听端口。
    """
    cfg = load()
    host = "0.0.0.0" if cfg.get("share_mode") else "127.0.0.1"
    port = None
    env_port = os.environ.get("DOCELL_PORT") or os.environ.get("FILL_PORT")
    if env_port:
        try:
            port = int(env_port)
        except ValueError:
            port = None
    if port is None:
        try:
            port = int(cfg.get("port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        # 启动期覆盖：旧版占着配置端口时，本实例改用另一个端口；配置端口真正改掉后覆盖自然失效
        port = port_for_config(port)
    return host, port


def set_runtime(host: str, port: int, error: str = "", managed: bool = True) -> None:
    """登记服务实际绑定的监听地址（由 ListenerManager 在绑定/切换后调用）。"""
    global _runtime
    with _runtime_cond:
        _runtime = {
            "managed": bool(managed),
            "host": str(host or ""),
            "port": int(port or 0),
            "error": str(error or ""),
        }
        _runtime_cond.notify_all()


def runtime() -> Dict:
    with _runtime_lock:
        return dict(_runtime)


def wait_bound(host: Optional[str] = None, port: Optional[int] = None,
               timeout: float = 3.0) -> bool:
    """等监听地址切换到目标值（保存共享设置后调用，让改动同步生效）。

    没有监听管理器（例如只调用 API 函数的单元场景）时直接返回 True。
    绑定失败已回滚时立刻返回 False，不让用户白等。
    """
    if host is None or port is None:
        host, port = desired_binding()
    deadline = time.time() + max(0.0, timeout)
    with _runtime_cond:
        if not _runtime.get("managed"):
            return True
        while True:
            rt = _runtime
            matched = (rt.get("host") == host and int(rt.get("port") or 0) == int(port))
            if matched and not rt.get("error"):
                return True
            if rt.get("error") and not matched:
                return False
            remaining = deadline - time.time()
            if remaining <= 0:
                return matched
            _runtime_cond.wait(min(remaining, 0.15))


def _clean_whitelist(value) -> List[str]:
    """只保留合法的 IP / CIDR，顺带去掉空白与重复。"""
    out: List[str] = []
    if isinstance(value, str):
        value = [v for v in value.replace(",", "\n").splitlines()]
    if not isinstance(value, (list, tuple)):
        return out
    for item in value:
        text = str(item or "").strip()
        if not text:
            continue
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError:
            continue
        text = str(net)
        if text not in out:
            out.append(text)
    return out


# ---------------------------------------------------------------- 口令

def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ROUNDS
    ).hex()


def normalize_whitelist(value) -> List[str]:
    """对外暴露的白名单清洗函数（供 API 层复用）。"""
    return _clean_whitelist(value)


def set_password(password: str) -> None:
    """设置访问口令；传空字符串表示清除口令。"""
    password = (password or "").strip()
    with _lock:
        if not password:
            save({"password_hash": "", "salt": ""})
            return
        salt = secrets.token_hex(16)
        save({"salt": salt, "password_hash": _hash(password, salt)})


def has_password() -> bool:
    return bool(load().get("password_hash"))


def verify_password(password: str) -> bool:
    cfg = load()
    stored = cfg.get("password_hash") or ""
    salt = cfg.get("salt") or ""
    if not stored or not salt:
        return False
    return hmac.compare_digest(stored, _hash(password or "", salt))


# ---------------------------------------------------------------- token

_tokens: Dict[str, float] = {}
_token_lock = threading.Lock()


def issue_token() -> str:
    token = secrets.token_urlsafe(24)
    with _token_lock:
        now = time.time()
        for key, expire in list(_tokens.items()):
            if expire < now:
                _tokens.pop(key, None)
        _tokens[token] = now + TOKEN_TTL
    return token


def check_token(token: str) -> bool:
    if not token:
        return False
    with _token_lock:
        expire = _tokens.get(token)
        if not expire:
            return False
        if expire < time.time():
            _tokens.pop(token, None)
            return False
        return True


def revoke_token(token: str) -> None:
    with _token_lock:
        _tokens.pop(token, None)


def reset_tokens() -> None:
    """改口令或退出共享模式时，让已发出的 token 立即失效。"""
    with _token_lock:
        _tokens.clear()


# ---------------------------------------------------------------- 访问判定

def is_local(ip: str) -> bool:
    return ip in ("127.0.0.1", "::1", "localhost")


def ip_allowed(ip: str) -> bool:
    """来源是否命中白名单（命中即免密）。"""
    if is_local(ip):
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for item in load().get("whitelist") or []:
        try:
            if addr in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            continue
    return False


def need_password(ip: str) -> bool:
    """该来源是否需要输入口令。"""
    cfg = load()
    if not cfg.get("share_mode"):
        return False            # 本机模式：本来就不对外开放
    if ip_allowed(ip):
        return False            # 白名单（含本机）免密
    return bool(cfg.get("password_hash"))


def blocked_reason(ip: str) -> Optional[str]:
    """返回 None 表示放行；否则为拒绝原因。

    共享模式下如果既没设口令、又不在白名单，等同对局域网完全敞开，
    这里直接拒绝，避免"忘了设密码"变成数据泄露。
    """
    cfg = load()
    if not cfg.get("share_mode"):
        return None if is_local(ip) else "当前为仅本机模式"
    if ip_allowed(ip):
        return None
    if cfg.get("password_hash"):
        return "needs_password"
    return "共享模式未设置访问口令，已拒绝非白名单访问"


def remote_host_actions_allowed(ip: str) -> bool:
    """远程来源能否触发"打开目录 / 打开文件 / 打印"（默认不行）。"""
    if is_local(ip):
        return True
    cfg = load()
    return bool(cfg.get("share_mode") and cfg.get("allow_remote_host_actions"))


# ---------------------------------------------------------------- 网络地址

def _unix_interface_addrs() -> List[str]:
    """用 ioctl 取每张网卡的 IPv4（标准库实现，仅 Unix）。"""
    try:
        import fcntl
        import struct
    except ImportError:
        return []
    found: List[str] = []
    try:
        names = socket.if_nameindex()
    except OSError:
        return found
    for _idx, name in names:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            packed = fcntl.ioctl(
                sock.fileno(), 0x8915,  # SIOCGIFADDR
                struct.pack("256s", name[:15].encode("utf-8")),
            )
            found.append(socket.inet_ntoa(packed[20:24]))
        except OSError:
            continue
        finally:
            if sock:
                sock.close()
    return found


def lan_addresses() -> List[str]:
    """枚举本机可能可被同事访问的 IPv4 地址。

    多网卡（VPN / 虚拟网卡 / Docker）时不做猜测，全部列出让使用者选，
    前端展示成下拉，避免自动挑中错的那个。
    """
    found: List[str] = []

    def add(ip: str) -> None:
        if not ip:
            return
        try:
            addr = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        text = str(addr)
        if text not in found:
            found.append(text)

    # 1) 默认出口地址：UDP connect 不会真的发包，但能拿到路由选中的本机地址
    for probe in ("8.8.8.8", "223.5.5.5", "1.1.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.3)
                s.connect((probe, 80))
                add(s.getsockname()[0])
        except OSError:
            continue

    # 2) Linux/macOS：直接问网卡（容器、多网卡、只有 docker0 时最可靠）
    if not sys.platform.startswith("win"):
        for addr in _unix_interface_addrs():
            add(addr)

    # 3) 主机名解析（有些机器没有默认路由，只能靠这个）
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            add(addr)
    except OSError:
        pass

    return found


def primary_address() -> str:
    items = lan_addresses()
    return items[0] if items else ""


def public_state(ip: str = "127.0.0.1", port: int = DEFAULT_PORT) -> Dict:
    """给前端的状态：够渲染地址栏与登录框，不含口令哈希。"""
    cfg = load()
    want_pw = need_password(ip)
    rt = runtime()
    want_host, want_port = desired_binding()
    bound_matches = None
    if rt.get("managed"):
        bound_matches = (
            rt.get("host") == want_host
            and int(rt.get("port") or 0) == int(want_port)
            and not rt.get("error")
        )
    return {
        "share_mode": bool(cfg.get("share_mode")),
        "port": int(port),
        "has_password": has_password(),
        "need_password": want_pw,
        "allowed": blocked_reason(ip) is None,
        "whitelist": list(cfg.get("whitelist") or []),
        "allow_remote_host_actions": bool(cfg.get("allow_remote_host_actions")),
        "remote_host_actions": remote_host_actions_allowed(ip),
        "local_url": f"http://127.0.0.1:{port}",
        "lan_addresses": lan_addresses(),
        "lan_urls": [f"http://{a}:{port}" for a in lan_addresses()],
        "primary_lan_url": f"http://{primary_address()}:{port}" if primary_address() else "",
        "is_local": is_local(ip),
        # 实际监听情况：热切换后 bound_host/bound_port 会立刻变成新值
        "bound_host": rt.get("host") or "",
        "bound_port": int(rt.get("port") or 0),
        "bound_error": rt.get("error") or "",
        "bound_matches": bound_matches,
    }
