#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocFill 文档填充工具 —— 统一启动入口（跨平台）
================================================
Windows / 信创Linux（麒麟、统信、深度）/ macOS 通用，一条命令启动：

    python start.py

启动器会自动：
  1. 检查 Python 版本与项目完整性
  2. 选择可用端口（默认 8765，被占用则自动顺延）
  3. 在后台启动本地服务（仅监听 127.0.0.1，数据不出本机）
  4. 打开系统默认浏览器进入界面
  5. 等待期间按 Ctrl+C 可优雅停止

设计目标：像专业软件一样，一个入口、一份体验，不含平台专属脚本。
"""

import os
import sys
import socket
import time
import webbrowser
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 版本号只有一个来源：app_paths.APP_VERSION（与桌面端、网页服务、exe 资源一致）
try:
    from app_paths import APP_VERSION as VERSION
except Exception:  # 极端情况下兜底，避免启动器直接崩
    VERSION = "1.2.2"

DEFAULT_PORT = int(os.environ.get("DOCELL_PORT", "8765"))
BANNER = r"""
   ____       _   _  ___ _   _  _____
  |  _ \ __ _| |_(_)/ __| |_| ||_   _|_ __ ___   __ _ _ __
  | |_) / _` | __| | \__ \ __| |  | || |_  _ \ / _` | '_ \
  |  __/ (_| | |_| |___) | |_| |  | || | || | | (_| | | | |
  |_|   \__,_|\__|_|____/ \__|_|  |_||_||_| |_|\__,_|_| |_|
"""


def _check_environment() -> bool:
    """启动前自检：版本、核心文件、依赖。返回是否可继续。"""
    problems = []
    if sys.version_info < (3, 8):
        problems.append(f"Python 版本过低（{sys.version.split()[0]}），需要 3.8 或更高")

    for rel in ("webapp/server.py", "webapp/static/index.html",
                "core/renderer.py", "core/parser.py", "config/settings.py"):
        if not (ROOT / rel).exists():
            problems.append(f"缺少必要文件：{rel}")

    if problems:
        print("启动自检未通过：")
        for p in problems:
            print("  ✗ " + p)
        return False
    print(f"  ✓ 环境自检通过（Python {sys.version.split()[0]}）")
    return True


def _port_available(port: int, host: str = "0.0.0.0") -> bool:
    """检测端口是否可用。

    用 0.0.0.0 探测：只要别的进程在任意网卡上占了这个端口，
    我们绑 0.0.0.0（共享模式）或 127.0.0.1 都会失败，所以这样判最稳。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) != 0


def _configured_port() -> int:
    """优先级：环境变量 > 界面上保存的共享端口 > 内置默认值。"""
    env = os.environ.get("DOCELL_PORT") or os.environ.get("FILL_PORT")
    if env:
        try:
            return int(env)
        except ValueError:
            pass
    try:
        from webapp import share
        return int(share.load().get("port") or share.DEFAULT_PORT)
    except Exception:
        return DEFAULT_PORT


def _pick_port(skip_base: bool = False) -> int:
    """选一个可用端口：默认端口被占用则顺延最多 20 个。

    skip_base=True：已知默认端口上是「旧版本的 DocFill」，不要复用它，直接从下一个端口开始找。
    """
    base = _configured_port()
    if not skip_base and _port_available(base):
        return base
    if skip_base:
        print(f"  正在寻找其他可用端口（跳过被旧版占用的 {base}）…")
    else:
        print(f"  端口 {base} 已被占用，正在寻找可用端口…")
    for p in range(base + 1, min(base + 21, 65536)):
        if _port_available(p):
            return p
    raise RuntimeError(
        f"端口 {base}~{base + 20} 都被占用，"
        f"可设置环境变量 DOCELL_PORT 指定其他端口"
    )


def _open_browser_later(url: str, delay: float = 1.2):
    """服务起来后再开浏览器，避免打开过早显示连接失败。"""
    def _open():
        if os.environ.get("DOCELL_NO_BROWSER"):
            return
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass  # 无图形界面/无浏览器时静默，用户可手动打开
    threading.Thread(target=_open, daemon=True).start()


def _to_feature_urls(port: int) -> dict:
    base = f"http://127.0.0.1:{port}"
    return {"base": base, "health": base + "/api/health"}


def main():
    print(BANNER)
    print(f"  DocFill 文档智能解析与批量填充工具  v{VERSION}  ·  Web 版")
    print("=" * 62)
    print("正在启动…")

    if not _check_environment():
        input("\n按回车键退出…")
        sys.exit(1)

    try:
        from webapp.server import Handler, ListenerManager, probe_info
        from webapp import share
    except Exception as e:
        print(f"  ✗ 加载服务失败：{type(e).__name__}: {e}")
        input("\n按回车键退出…")
        sys.exit(1)

    # 已有同版本实例在跑：直接复用，绝不再起一个（多实例会让页面时好时坏）
    base_port = _configured_port()
    info = probe_info(base_port)
    stale_since = None
    if info:
        running_version = str(info.get("version") or "")
        if running_version == VERSION:
            url = f"http://127.0.0.1:{base_port}"
            print(f"  ✓ 检测到 DocFill 已在运行：{url}")
            print("  ✓ 直接打开浏览器，不重复启动服务")
            _open_browser_later(url, delay=0.3)
            time.sleep(2.5)
            return
        # 端口上是旧版本的进程（改代码后没重启、或旧版还在跑）：绝不能复用，
        # 否则页面是新的、后台是旧的，新功能全都看不到。自动换端口启动新版。
        stale_since = running_version or "未知"
        print(f"  ! 检测到端口 {base_port} 上运行的仍是旧版本 v{stale_since}，当前代码是 v{VERSION}")
        print("    → 不复用旧服务；将在下一个可用端口启动新版本（旧服务可稍后关掉）")

    skip_base = stale_since is not None
    try:
        port = _pick_port(skip_base=skip_base)
    except RuntimeError as e:
        print("  ✗ " + str(e))
        input("\n按回车键退出…")
        sys.exit(1)

    if skip_base:
        # 让热切换/状态展示知道：配置端口被旧版占着，本实例实际用 port
        share.set_port_override(base_port, port)

    share_cfg = share.load()
    host = "0.0.0.0" if share_cfg.get("share_mode") else "127.0.0.1"
    try:
        manager = ListenerManager(port, Handler)
    except OSError as e:
        print(f"  ✗ 无法绑定 {host}:{port} —— {e}")
        input("\n按回车键退出…")
        sys.exit(1)

    urls = _to_feature_urls(port)
    if share_cfg.get("share_mode"):
        lan = share.lan_addresses()
        if lan:
            print("  内网地址（发给同事）：")
            for addr in lan:
                print(f"    http://{addr}:{port}")
        else:
            print("  未检测到局域网地址，请确认已连接内网")
    thread = threading.Thread(target=manager.serve_forever, daemon=True)
    thread.start()

    print()
    print("  " + "=" * 58)
    print(f"  ✓ 服务已就绪：{urls['base']}")
    if stale_since:
        print(f"  ! 旧版本 v{stale_since} 还占着端口 {base_port}，本实例改用新端口 {port} 运行")
        print("    （旧窗口可以关掉；关掉后下次启动会自动回到默认端口）")
    print("  ✓ 浏览器将自动打开；若未打开，请手动复制上面的地址")
    print("  ✓ 所有数据仅在本机处理，不会上传到任何服务器")
    print("  ✓ 内网共享开关与端口在界面保存后立即生效，无需重启")
    print("  " + "=" * 58)
    print("  按 Ctrl+C 停止服务")
    print()

    _open_browser_later(urls["base"])

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n正在停止服务…")
        manager.close()
        print("已停止，再见。")


if __name__ == "__main__":
    main()
