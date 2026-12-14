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

from webapp import api, workspace as ws

try:
    from http.server import ThreadingHTTPServer
except ImportError:  # pragma: no cover
    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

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
                self._download(qs)
                return
            handler = self.GET_ROUTES.get(path)
            if handler is None:
                self._send_json({"error": "未知的 GET 路径: " + path}, status=404)
                return
            result = handler({}, qs)
            self._send_json(result)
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
            result = handler(body, qs)
            self._send_json(result)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": f"{type(e).__name__}: {e}"}, status=400)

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
    port = int(os.environ.get("DOCELL_PORT", os.environ.get("FILL_PORT", "8765")))
    host = "127.0.0.1"
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"{APP_TITLE} 启动：http://{host}:{port}")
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
