"""
DocFill 本地 Web 服务（工作区版 / 零第三方依赖）
=================================================
把桌面端的核心能力包装成本机 HTTP API，浏览器只做界面入口。

设计原则：
  1. 仅用 Python 标准库 http.server，离线可用、跨平台、打包体积小；
  2. 全部业务逻辑复用 core/ 模块，不重写核心代码（见 webapp/api.py）；
  3. 以文件为中心：模板/名单落到本地目录，状态复用 .docfill_state，与桌面端互通；
  4. 服务只监听 127.0.0.1，数据不出机器；
  5. 上传文件以 base64 走 JSON，落盘为真实文件；生成结果写入本地 output 目录，
     同时支持打包 zip 下载。

启动：python webapp/server.py  （默认端口 8765，可用环境变量 DOCELL_PORT 改）
"""

import base64
import json
import mimetypes
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import api, share, workspace as ws

try:
    from http.server import ThreadingHTTPServer
except ImportError:  # pragma: no cover
    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True


class DocFillServer(ThreadingHTTPServer):
    """独占端口的服务类。

    HTTPServer 默认 allow_reuse_address=True，在 Windows 上这会允许两个进程
    同时监听同一端口：请求被随机分给其中一个，命中已停止服务的实例时就
    表现为「页面打不开 / 连接被重置」。这里关掉它，让第二个实例绑定时
    直接失败，从而被 start.py 的「已有实例探测」拦下并复用现有实例。
    """
    allow_reuse_address = False
    daemon_threads = True


def probe_running(port: int, timeout: float = 1.5) -> bool:
    """该端口上是否已有一个健康的 DocFill 服务在运行。"""
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
            return bool(data.get("ok")) and "version" in data
    except Exception:
        return False

APP_TITLE = "DocFill 本地服务"
from app_paths import APP_VERSION as VERSION  # 与桌面端共用一个版本号
STATIC_DIR = Path(__file__).resolve().parent / "static"

# 需要把 content_b64 解码为 bytes 的路由
BINARY_ROUTES = {
    "/api/template/upload": "content",
    "/api/roster/import": "content",
    "/api/config/restore": "content",
    "/api/legacy/convert": "files",
}

# 这些接口会在"运行服务的那台电脑"上执行动作（弹窗口、发打印任务），
# 远程访问时默认不放开，避免同事一点就在你桌面上弹出 Word。
HOST_ACTION_ROUTES = {"/api/open-folder", "/api/open-files", "/api/print"}

# 共享设置只允许在主机上改，避免白名单里的人把口令或白名单改掉
SHARE_ADMIN_ROUTES = {"/api/share/config"}


def _first(qs, key, default=""):
    vals = qs.get(key)
    return vals[0] if vals else default


class Handler(BaseHTTPRequestHandler):
    # 本地单用户服务：每次请求后关闭连接，避免 HTTP/1.1 keep-alive
    # 在部分浏览器/代理下出现请求挂起（POST 复用连接不返回）。
    protocol_version = "HTTP/1.0"
    server_version = "DocFillWeb/" + VERSION

    def log_message(self, fmt, *args):
        if "/api/health" not in (self.path or ""):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------- 响应工具 ----------
    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, data, content_type, status=200, extra_headers=None):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _send_file(self, path):
        if not path.is_file():
            self._send_json({"error": "文件不存在"}, status=404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send_bytes(path.read_bytes(), ctype)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求体不是合法 JSON")

    # ---------- 内网共享：来源判定与鉴权 ----------
    # 这几个路径不拦：登录要能进，前端要能先问"要不要密码"。
    OPEN_GET = {"/api/health", "/api/share/state"}
    OPEN_POST = {"/api/auth/login", "/api/auth/logout"}

    def _client_ip(self) -> str:
        try:
            return str(self.client_address[0])
        except (IndexError, TypeError):
            return "127.0.0.1"

    def _request_token(self) -> str:
        token = (self.headers.get("X-DocFill-Token") or "").strip()
        if token:
            return token
        # 下载走浏览器跳转，带不了 header，允许 ?token= 传
        try:
            return (_first(parse_qs(urlparse(self.path).query), "token") or "").strip()
        except Exception:
            return ""

    def _guard(self, path: str, is_post: bool = False) -> bool:
        """通过返回 True；否则已写好响应并返回 False。"""
        ip = self._client_ip()
        is_local = share.is_local(ip)

        if not share.load().get("share_mode"):
            # 仅本机模式：socket 本就绑在 127.0.0.1，这里再兜一道
            if is_local:
                return True
            self._send_json({"error": "当前为仅本机模式，未开启内网共享",
                             "share_mode": False}, status=403)
            return False

        if path in SHARE_ADMIN_ROUTES and not is_local:
            self._send_json({"error": "共享设置只能在运行服务的主机上修改"}, status=403)
            return False

        if path in self.OPEN_GET or path in self.OPEN_POST:
            return True

        if share.ip_allowed(ip):
            return True

        if not share.has_password():
            self._send_json({
                "error": "已开启内网共享但未设置访问口令，已拒绝非白名单访问",
                "share_mode": True, "need_password": False,
            }, status=403)
            return False

        if share.check_token(self._request_token()):
            return True

        self._send_json({"error": "需要访问口令", "need_password": True,
                         "share_mode": True}, status=401)
        return False

    def _host_action_allowed(self) -> bool:
        """打开目录/文件、打印都是"在主机上"的动作，远程默认不放行。"""
        ip = self._client_ip()
        if share.remote_host_actions_allowed(ip):
            return True
        self._send_json({
            "error": "打开文件 / 打印只在主机上执行；远程请使用【下载】",
            "host_only": True,
        }, status=403)
        return False

    # ---------- 路由表 ----------
    GET_ROUTES = {
        "/api/health": api.health,
        "/api/businesses": api.businesses,
        "/api/template/list": api.template_list,
        "/api/variables/state": api.variables_state,
        "/api/number/state": api.number_state,
        "/api/roster/state": api.roster_state,
        "/api/roster/trash": api.roster_trash,
        "/api/settings": api.settings_get,
        "/api/rules": api.rules_get,
        "/api/history": api.history_list,
        "/api/legacy/backends": api.legacy_backends,
        "/api/share/state": api.share_state,
    }

    POST_ROUTES = {
        "/api/business/create": api.create_business,
        "/api/business/delete": api.delete_business,
        "/api/template/upload": api.template_upload,
        "/api/template/delete": api.template_delete,
        "/api/template/rename-vars": api.rename_variables,
        "/api/variables/apply-last": api.apply_last,
        "/api/variables/save-last": api.save_last,
        "/api/variables/preview": api.preview_values,
        "/api/parse": api.parse_text,
        "/api/evaluate": api.evaluate_expr,
        "/api/filename": api.filename_preview,
        "/api/preflight": api.preflight_check,
        "/api/number/set-next": api.number_set_next,
        "/api/number/rollback": api.number_rollback,
        "/api/generate/single": api.generate_single,
        "/api/generate/batch": api.roster_generate,
        "/api/next-case": api.next_case,
        "/api/roster/batch/create": api.batch_create,
        "/api/roster/batch/rename": api.batch_rename,
        "/api/roster/batch/delete": api.batch_delete,
        "/api/roster/batch/activate": api.batch_activate,
        "/api/roster/save-rows": api.roster_save_rows,
        "/api/roster/add-row": api.roster_add_row,
        "/api/roster/duplicate-row": api.roster_duplicate_row,
        "/api/roster/import": api.roster_import,
        "/api/roster/add-rows": api.roster_add_rows,
        "/api/roster/export": api.roster_export,
        "/api/roster/bulk-set": api.roster_bulk_set,
        "/api/roster/delete-rows": api.roster_delete_rows,
        "/api/roster/restore-trash": api.roster_restore_trash,
        "/api/settings": api.settings_set,
        "/api/rules": api.rules_set,
        "/api/history/restore": api.history_restore,
        "/api/history/clear": api.history_clear,
        "/api/config/backup": api.config_backup,
        "/api/config/restore": api.config_restore,
        "/api/legacy/convert": api.legacy_convert,
        "/api/open-folder": api.open_folder,
        "/api/open-files": api.open_files_api,
        "/api/print": api.print_files_api,
        "/api/auth/login": api.auth_login,
        "/api/auth/logout": api.auth_logout,
        "/api/share/config": api.share_config,
        "/api/download/bundle": api.download_bundle,
    }

    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._send_file(STATIC_DIR / "index.html")
                return
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                target = (STATIC_DIR / rel).resolve()
                if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
                    self._send_json({"error": "非法路径"}, status=403)
                    return
                self._send_file(target)
                return
            if path == "/api/download":
                if not self._guard(path):
                    return
                self._download(qs)
                return
            handler = self.GET_ROUTES.get(path)
            if handler is None:
                self._send_json({"error": "未知的 GET 路径: " + path}, status=404)
                return
            if not self._guard(path):
                return
            result = handler({"_ip": self._client_ip(),
                              "_port": self._server_port()}, qs)
            self._send_json(result)
        except ValueError as e:
            self._send_json({"error": str(e)}, status=400)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": f"{type(e).__name__}: {e}"}, status=400)

    def do_POST(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        try:
            body = self._read_body()
            self._decode_binary(path, body)
            handler = self.POST_ROUTES.get(path)
            if handler is None:
                self._send_json({"error": "未知的 POST 路径: " + path}, status=404)
                return
            if not self._guard(path, is_post=True):
                return
            if path in HOST_ACTION_ROUTES and not self._host_action_allowed():
                return
            body["_ip"] = self._client_ip()
            body["_port"] = self._server_port()
            body["_token"] = self._request_token()
            result = handler(body, qs)
            self._send_json(result)
        except ValueError as e:
            self._send_json({"error": str(e)}, status=400)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": f"{type(e).__name__}: {e}"}, status=400)

    def _server_port(self) -> int:
        try:
            return int(self.server.server_address[1])
        except (AttributeError, IndexError, TypeError, ValueError):
            return 0

    def _decode_binary(self, path, body):
        """把 base64 字段解码成 bytes，供 api 层落盘。"""
        if path == "/api/legacy/convert":
            for item in (body.get("files") or []):
                if item.get("content_b64") is not None:
                    item["content"] = base64.b64decode(item["content_b64"] or "")
            return
        key = BINARY_ROUTES.get(path)
        if key and body.get("content_b64") is not None:
            body[key] = base64.b64decode(body["content_b64"] or "")

    def _download(self, qs):
        """下载本地文件（限 output / .docfill_state / config 目录内）。"""
        path_str = _first(qs, "path")
        if not path_str:
            self._send_json({"error": "缺少 path 参数"}, status=400)
            return
        p = Path(path_str).resolve()
        allowed = [ws.OUTPUT_DIR.resolve(), ws.STATE_DIR.resolve(), ws.CONFIG_DIR.resolve()]
        if not any(root in p.parents or p == root for root in allowed):
            self._send_json({"error": "不允许下载该路径"}, status=403)
            return
        if not p.is_file():
            self._send_json({"error": "文件不存在"}, status=404)
            return
        filename = p.name.encode("ascii", "ignore").decode() or "download"
        self._send_bytes(p.read_bytes(), "application/octet-stream", extra_headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        })


def main():
    ws.ensure_dirs()
    api.init_workspace_settings()
    cfg = share.load()
    port = int(os.environ.get("DOCELL_PORT")
               or os.environ.get("FILL_PORT")
               or cfg.get("port") or share.DEFAULT_PORT)
    host = "0.0.0.0" if cfg.get("share_mode") else "127.0.0.1"

    # 已有实例在跑就直接复用，绝不再绑一个（多实例会让页面时好时坏）
    if probe_running(port):
        print(f"DocFill 已在运行：http://127.0.0.1:{port}")
        print("直接用浏览器打开上面的地址即可，不需要重复启动。")
        return

    try:
        srv = DocFillServer((host, port), Handler)
    except OSError as e:
        print(f"启动失败：{host}:{port} 无法监听（{e}）。")
        print("端口被其他程序占用时，可用 DOCELL_PORT=9000 指定其他端口。")
        raise SystemExit(1)

    print(f"{APP_TITLE} 启动：http://127.0.0.1:{port}")
    if cfg.get("share_mode"):
        addrs = share.lan_addresses()
        if addrs:
            for addr in addrs:
                print(f"  内网访问：http://{addr}:{port}")
        else:
            print("  内网访问：未检测到可用的局域网地址（可能还没连内网）")
        print(f"  访问控制：白名单 {len(cfg.get('whitelist') or [])} 条"
              + (f"，其余来源需口令" if cfg.get("password_hash")
                 else "，未设口令（非白名单将被拒绝）"))
    else:
        print("  仅本机模式；要让同事访问，在界面【设置 → 内网共享】里开启")
    print(f"模板目录：{ws.TEMPLATES_DIR}")
    print(f"输出目录：{ws.OUTPUT_DIR}")
    print("按 Ctrl+C 停止服务")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
