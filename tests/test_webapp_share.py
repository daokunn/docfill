"""内网共享与访问控制测试。

分两层：

* HTTP 层：共享状态接口、配置校验、打包下载、start.py 能否正常拉起服务；
* 进程内：直接构造「来源 IP」调用 Handler._guard，覆盖白名单免密、口令
  token、远程改配置被拒、远程触发打印被拒这些分支——这些用真实请求测不到，
  因为测试机自己永远是 127.0.0.1。
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 进程内夹具

@pytest.fixture
def share_env(tmp_path, monkeypatch):
    """把 share 模块的配置与 token 都指到临时位置，避免碰仓库。"""
    from webapp import share

    monkeypatch.setattr(share, "CONFIG_PATH", tmp_path / "webapp.json")
    monkeypatch.setattr(share, "_cache", None)
    monkeypatch.setattr(share, "_tokens", {})
    yield share
    monkeypatch.setattr(share, "_cache", None)


class FakeHandler:
    """借用 Handler 的鉴权方法，但不走真实 socket。"""

    def __init__(self, ip, headers=None, path="/api/businesses"):
        from webapp.server import Handler

        self._h = Handler
        self.client_address = (ip, 54321)
        self.headers = headers or {}
        self.path = path
        self.sent = None

    def _send_json(self, obj, status=200):
        self.sent = (status, obj)

    def _send_bytes(self, *a, **k):  # pragma: no cover
        self.sent = ("bytes", a)

    # 把 Handler 上的方法借过来
    def __getattr__(self, item):
        attr = getattr(self._h, item)
        if callable(attr):
            return attr.__get__(self, FakeHandler)
        return attr


def _handler(ip, headers=None, path="/api/businesses"):
    return FakeHandler(ip, headers, path)


# ---------------------------------------------------------------- 单元：配置

def test_default_is_local_only(share_env):
    cfg = share_env.load()
    assert cfg["share_mode"] is False
    assert cfg["port"] == 8765
    assert cfg["whitelist"] == []


def test_whitelist_normalize_filters_bad_entries(share_env):
    cleaned = share_env.normalize_whitelist(
        "192.168.1.0/24\n\n 10.0.0.5 \nnot-an-ip\n192.168.1.9"
    )
    assert "192.168.1.0/24" in cleaned
    assert "10.0.0.5/32" in cleaned
    assert "192.168.1.9/32" in cleaned
    assert all("not-an-ip" not in x for x in cleaned)


def test_password_stored_as_hash(share_env):
    share_env.save({"share_mode": True})
    share_env.set_password("abcd1234")
    raw = (share_env.CONFIG_PATH).read_text(encoding="utf-8")
    assert "abcd1234" not in raw
    assert share_env.verify_password("abcd1234") is True
    assert share_env.verify_password("wrong") is False
    assert share_env.has_password() is True

    share_env.set_password("")
    assert share_env.has_password() is False


def test_whitelist_matching(share_env):
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    assert share_env.ip_allowed("192.168.1.77") is True
    assert share_env.ip_allowed("192.168.2.77") is False
    assert share_env.ip_allowed("127.0.0.1") is True
    assert share_env.ip_allowed("not-an-ip") is False


# ---------------------------------------------------------------- 单元：鉴权

def test_local_mode_rejects_remote(share_env):
    h = _handler("192.168.1.50")
    assert h._guard("/api/businesses") is False
    assert h.sent[0] == 403


def test_local_mode_allows_localhost(share_env):
    h = _handler("127.0.0.1")
    assert h._guard("/api/businesses") is True


def test_whitelist_ip_needs_no_password(share_env):
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    h = _handler("192.168.1.50")
    assert h._guard("/api/businesses") is True
    assert share_env.public_state("192.168.1.50")["need_password"] is False


def test_outside_whitelist_needs_password(share_env):
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    share_env.set_password("abcd1234")

    h = _handler("10.1.2.3")
    assert h._guard("/api/businesses") is False
    assert h.sent[0] == 401 and h.sent[1]["need_password"] is True

    token = share_env.issue_token()
    h2 = _handler("10.1.2.3", headers={"X-DocFill-Token": token})
    assert h2._guard("/api/businesses") is True

    # token 也能从 query 传（下载走浏览器跳转，带不了 header）
    h3 = _handler("10.1.2.3", path="/api/download?path=x&token=" + token)
    assert h3._guard("/api/businesses") is True


def test_expired_token_rejected(share_env):
    share_env.save({"share_mode": True})
    share_env.set_password("abcd1234")
    token = share_env.issue_token()
    share_env._tokens[token] = time.time() - 1
    h = _handler("10.1.2.3", headers={"X-DocFill-Token": token})
    assert h._guard("/api/businesses") is False
    assert h.sent[0] == 401


def test_shared_without_password_rejects_strangers(share_env):
    """开了共享却忘了设口令：非白名单来源应被直接拒绝，而不是放进来。"""
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    h = _handler("10.1.2.3")
    assert h._guard("/api/businesses") is False
    assert h.sent[0] == 403
    assert "口令" in h.sent[1]["error"]


def test_health_and_state_open_without_token(share_env):
    """没登录也要能问"要不要密码"，否则前端没法显示登录框。"""
    share_env.save({"share_mode": True})
    share_env.set_password("abcd1234")
    assert _handler("10.1.2.3")._guard("/api/share/state") is True
    assert _handler("10.1.2.3")._guard("/api/health") is True


def test_share_config_host_only(share_env):
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    remote = _handler("192.168.1.50", path="/api/share/config")
    assert remote._guard("/api/share/config") is False
    assert remote.sent[0] == 403

    local = _handler("127.0.0.1", path="/api/share/config")
    assert local._guard("/api/share/config") is True


def test_remote_host_actions_blocked_by_default(share_env):
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    h = _handler("192.168.1.50")
    assert h._host_action_allowed() is False
    assert h.sent[0] == 403 and h.sent[1]["host_only"] is True

    share_env.save({"allow_remote_host_actions": True})
    assert _handler("192.168.1.50")._host_action_allowed() is True
    # 本机永远允许
    assert _handler("127.0.0.1")._host_action_allowed() is True


def test_public_state_has_no_secret(share_env):
    share_env.save({"share_mode": True, "whitelist": ["192.168.1.0/24"]})
    share_env.set_password("abcd1234")
    state = share_env.public_state("10.1.2.3", 8765)
    assert "password_hash" not in state and "salt" not in state
    assert state["need_password"] is True
    assert state["local_url"].endswith(":8765")


# ---------------------------------------------------------------- HTTP：接口

def test_share_state_endpoint(api):
    status, data = api.get("/api/share/state")
    assert status == 200, data
    st = data["state"]
    for key in ("share_mode", "port", "has_password", "need_password",
                "whitelist", "lan_addresses", "local_url", "is_local"):
        assert key in st, key
    assert st["is_local"] is True


def test_share_config_roundtrip_and_validation(api):
    status, data = api.post("/api/share/config", {
        "whitelist": "192.168.5.0/24\n10.9.9.9",
        "allow_remote_host_actions": True,
        "port": 8765,
    })
    assert status == 200, data
    assert data["state"]["whitelist"] == ["192.168.5.0/24", "10.9.9.9/32"]
    assert data["state"]["allow_remote_host_actions"] is True

    bad = api.post("/api/share/config", {"port": 70000})
    assert bad[0] == 400 and "端口" in bad[1]["error"]

    short = api.post("/api/share/config", {"password": "12"})
    assert short[0] == 400 and "4 位" in short[1]["error"]

    # 恢复默认，避免影响同 session 的其他用例
    status, data = api.post("/api/share/config", {
        "allow_remote_host_actions": False,
        "whitelist": "",
        "password": "",
    })
    assert status == 200 and data["state"]["whitelist"] == []


def test_login_when_local_is_free(api):
    status, data = api.post("/api/auth/login", {"password": "whatever"})
    assert status == 200 and data["ok"] is True


def test_download_bundle(api, app_dir):
    gen = Path(app_dir) / "generated"
    gen.mkdir(parents=True, exist_ok=True)
    (gen / "_bundle_a.txt").write_text("aaa", encoding="utf-8")
    (gen / "_bundle_b.txt").write_text("bbb", encoding="utf-8")

    status, data = api.post("/api/download/bundle", {
        "files": [str(gen / "_bundle_a.txt"), str(gen / "_bundle_b.txt"),
                  "/etc/passwd"],
    })
    assert status == 200, data
    zpath = Path(data["path"])
    assert zpath.is_file() and data["count"] == 2
    with zipfile.ZipFile(zpath) as zf:
        names = zf.namelist()
    assert any(n.endswith("_bundle_a.txt") for n in names)
    assert not any("passwd" in n for n in names)

    empty = api.post("/api/download/bundle", {"files": ["/etc/passwd"]})
    assert empty[0] == 400


# ---------------------------------------------------------------- 启动器冒烟

def test_start_py_boots(tmp_path):
    """start.py 是小白入口，必须能真正拉起服务（曾因引用已删函数而起不来）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    env = os.environ.copy()
    env.update({
        "DOCFILL_APP_DIR": str(tmp_path),
        "DOCELL_PORT": str(port),
        "DOCELL_NO_BROWSER": "1",
        "PYTHONUNBUFFERED": "1",
    })
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "start.py")],
        cwd=str(ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        ready = False
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.2)
        if not ready:
            out = b""
            try:
                out = proc.stdout.read() or b""
            except Exception:
                pass
            pytest.fail("start.py 未能启动服务：\n" + out.decode("utf-8", "replace")[-2000:])
        with urllib.request.urlopen(base + "/api/health", timeout=3) as r:
            data = json.loads(r.read())
        assert data["ok"] is True
        assert data["share_mode"] is False
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# ---------------------------------------------------------------- 热切换：开关共享 / 改端口无需重启

def test_share_toggle_and_port_change_take_effect_immediately(tmp_path):
    """共享开关与端口保存后立即重新绑定监听，不重启进程也能被同事访问。"""
    import http.client

    def free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def call(port, path, payload=None, timeout=10):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST" if payload is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    p1, p2 = free_port(), free_port()
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "webapp.json").write_text(
        json.dumps({"share_mode": False, "port": p1}), encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "DOCFILL_APP_DIR": str(tmp_path), "PYTHONUNBUFFERED": "1",
        # 不设置 DOCELL_PORT：让配置里的端口真正生效（测试热切换）
    })
    env.pop("DOCELL_PORT", None)
    env.pop("FILL_PORT", None)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "webapp" / "server.py")],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        ready = False
        deadline = time.time() + 25
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                if call(p1, "/api/health", timeout=1)[0] == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.15)
        assert ready, "测试服务未就绪"

        st = call(p1, "/api/share/state")[1]["state"]
        assert st["share_mode"] is False
        assert st["bound_host"] == "127.0.0.1" and st["bound_matches"] is True

        # 开启共享：返回即已切换（无需重启）
        t0 = time.time()
        status, data = call(p1, "/api/share/config", {"share_mode": True, "password": "abcd1234"})
        assert status == 200, data
        assert data["need_restart"] is False and data["applied"] is True
        assert data["state"]["bound_host"] == "0.0.0.0"
        assert data["state"]["bound_matches"] is True
        assert data["state"]["lan_urls"]
        assert time.time() - t0 < 3.0

        # 真实从局域网地址访问：未带 token 应返回 401 需要口令（证明 0.0.0.0 已生效）
        lan = data["state"]["lan_addresses"]
        if lan:
            conn = http.client.HTTPConnection(lan[0], p1, timeout=4)
            conn.request("GET", "/api/businesses")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            assert resp.status == 401 and body.get("need_password") is True

        # 关闭共享：立即切回仅本机
        status, data = call(p1, "/api/share/config", {"share_mode": False})
        assert status == 200 and data["applied"] is True
        assert data["state"]["bound_host"] == "127.0.0.1"
        assert data["state"]["bound_matches"] is True

        # 改端口：立即换到新端口监听，旧端口关闭
        status, data = call(p1, "/api/share/config", {"port": p2})
        assert status == 200 and data["applied"] is True
        assert data["state"]["bound_port"] == p2 and data["state"]["port"] == p2
        assert call(p2, "/api/health")[0] == 200
        try:
            call(p1, "/api/health", timeout=1.5)
            raise AssertionError("改端口后旧端口仍可访问")
        except AssertionError:
            raise
        except Exception:
            pass

        # 改到一个已被占用的端口：应立即报错并回滚，仍留在原端口 p2 上服务
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            busy_port = int(blocker.getsockname()[1])
            status, data = call(p2, "/api/share/config", {"port": busy_port})
            assert status == 200, data
            assert data["applied"] is False
            assert data["bind_error"], "绑定失败必须给出原因"
            assert data["state"]["port"] == p2
            assert data["state"]["bound_port"] == p2
            assert data["state"]["bound_host"] == "127.0.0.1"
            # 配置也回滚了：读回来的 port 仍是 p2
            st = call(p2, "/api/share/state")[1]["state"]
            assert st["port"] == p2 and st["bound_matches"] is True
            assert call(p2, "/api/health")[0] == 200
        finally:
            blocker.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# ---------------------------------------------------------------- 启动期端口覆盖（旧版占着默认端口）

def test_port_override_when_old_instance_holds_port(share_env, monkeypatch):
    """配置端口被旧版占着时，本实例实际用另一个端口；对外展示/热切换保持一致。"""
    share = share_env
    monkeypatch.setattr(share, "_port_override", None)
    try:
        share.save({"port": 8765, "share_mode": False})
        assert share.desired_binding() == ("127.0.0.1", 8765)
        share.set_port_override(8765, 8899)
        assert share.desired_binding() == ("127.0.0.1", 8899)
        assert share.port_for_config(8765) == 8899
        # 用户真正把配置端口改成别的值后，覆盖不再生效
        assert share.port_for_config(8770) == 8770
        # 监听运行态与覆盖后的目标一致 → bound_matches 为 True，界面不会误报
        share.set_runtime("127.0.0.1", 8899, "", managed=True)
        st = share.public_state("127.0.0.1", 8899)
        assert st["bound_port"] == 8899 and st["bound_matches"] is True
        share.clear_port_override()
        assert share.desired_binding()[1] == 8765
        assert share.public_state("127.0.0.1", 8899)["bound_matches"] is False
    finally:
        share.clear_port_override()
        share.set_runtime("", 0, "", managed=False)


def test_start_py_avoids_stale_version_on_same_port(tmp_path, monkeypatch):
    """端口上跑着旧版本 v1.2.0 时，start.py 不复用它，而是换端口拉起当前版本。"""
    import http.server
    import threading

    from app_paths import APP_VERSION

    class OldHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/health":
                body = json.dumps({"ok": True, "version": "1.2.0"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *a):
            pass

    old = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OldHandler)
    old_port = int(old.server_address[1])
    t = threading.Thread(target=old.serve_forever, daemon=True)
    t.start()

    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "webapp.json").write_text(
        json.dumps({"share_mode": False, "port": old_port}), encoding="utf-8")
    env = os.environ.copy()
    env.update({"DOCFILL_APP_DIR": str(tmp_path), "DOCELL_NO_BROWSER": "1", "PYTHONUNBUFFERED": "1"})
    env.pop("DOCELL_PORT", None)
    env.pop("FILL_PORT", None)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "start.py")],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    try:
        new_port = None
        deadline = time.time() + 30
        while time.time() < deadline and new_port is None:
            if proc.poll() is not None:
                break
            for p in range(old_port + 1, old_port + 21):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{p}/api/health", timeout=0.4) as r:
                        data = json.loads(r.read().decode("utf-8"))
                    if data.get("ok") and data.get("version") == APP_VERSION:
                        new_port = p
                        break
                except Exception:
                    continue
            if new_port is None:
                time.sleep(0.3)
        assert new_port is not None and new_port != old_port, "启动器没有换端口启动新版本"
        # 新实例的共享状态：端口与配置端口（旧端口）不同，但监听应与目标一致，不能误报不匹配
        with urllib.request.urlopen(f"http://127.0.0.1:{new_port}/api/share/state", timeout=3) as r:
            st = json.loads(r.read().decode("utf-8"))["state"]
        assert st["port"] == new_port
        assert st["bound_port"] == new_port and st["bound_matches"] is True
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate(timeout=5)
        old.shutdown()
        old.server_close()
    assert "旧版本 v1.2.0" in out and "不复用旧服务" in out
