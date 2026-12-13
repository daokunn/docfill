"""
DocFill 本地 Web 服务（零依赖版）
=================================
把桌面版的核心能力包装成本机 HTTP API，浏览器只做界面入口。

设计原则：
  1. 仅用 Python 标准库 http.server，无 FastAPI/uvicorn 等第三方依赖
     —— 离线可用、跨平台、打包体积小、启动快；
  2. 全部业务逻辑复用现有 core/ 模块，不重写核心代码；
  3. 服务只监听 127.0.0.1（仅本机可访问），数据不出机器；
  4. 上传文件以 base64 走 JSON，落盘到带 UUID 的会话临时目录，互不干扰；
  5. 生成结果打包成 zip 返回，过期会话自动清理。

启动：python webapp/server.py  （默认端口 8765，可用环境变量 DOCELL_PORT 改）
"""

import io
import os
import re
import sys
import json
import base64
import shutil
import tempfile
import time
import uuid
import zipfile
import mimetypes
import traceback
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

# ThreadingHTTPServer 在 Python 3.7+ 才有；信创 Linux 老版本可回退
try:
    from http.server import ThreadingHTTPServer
except ImportError:  # pragma: no cover
    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

# 保证从任意工作目录启动都能 import 到项目根模块
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---- 复用现有核心模块 ----
from core.scanner import extract_template_variable_specs
from core.parser import SmartParser
from core.expression import evaluate as eval_expression
from core.renderer import render_document
from core.table_import import read_table_file, TableImportError
from core.filename_builder import render_filename, builtin_context
from core.legacy_converter import convert_all, detect_backends
from core.generate_report import GenerateReport
from config.settings import get_settings

APP_TITLE = "DocFill 本地服务"
VERSION = "1.0.5"
SESSION_TTL = 3600 * 6  # 会话目录保留 6 小时

# 会话临时目录：钉在项目 .cache 下（跨平台，且不在 C 盘用户目录）
WORK_ROOT = ROOT / ".cache" / "webapp_sessions"
WORK_ROOT.mkdir(parents=True, exist_ok=True)
STATIC_DIR = Path(__file__).resolve().parent / "static"

_sessions: dict = {}
_sessions_lock = threading.Lock()


def _new_session() -> str:
    sid = uuid.uuid4().hex
    d = WORK_ROOT / sid
    for sub in ("templates", "data", "out", "converted"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    with _sessions_lock:
        _sessions[sid] = time.time()
    return sid


def _session_dir(sid: str) -> Path:
    with _sessions_lock:
        if sid not in _sessions:
            raise ValueError("会话不存在或已过期，请刷新页面")
        _sessions[sid] = time.time()
    d = WORK_ROOT / sid
    if not d.exists():
        raise ValueError("会话目录丢失，请刷新页面")
    return d


def _cleanup_expired():
    now = time.time()
    with _sessions_lock:
        expired = [s for s, ts in _sessions.items() if now - ts > SESSION_TTL]
        for sid in expired:
            shutil.rmtree(WORK_ROOT / sid, ignore_errors=True)
            _sessions.pop(sid, None)


def _safe_name(name: str) -> str:
    """清理上传文件名，去掉路径分隔符，避免目录穿越。"""
    name = os.path.basename(name or "file")
    return re.sub(r'[\\/:*?"<>|]', "_", name).strip() or "file"


def _save_b64(directory: Path, filename: str, content_b64: str) -> Path:
    """把 base64 内容落到会话目录，返回落盘路径。"""
    name = _safe_name(filename)
    raw = base64.b64decode(content_b64 or "")
    path = directory / name
    path.write_bytes(raw)
    return path


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DocFillWeb/" + VERSION

    # ---------------- 基础设施 ----------------
    def log_message(self, fmt, *args):
        # 精简日志，仅记录非健康检查
        if "/api/health" not in (self.path or ""):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, data: bytes, content_type: str, status=200, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _send_file(self, path: Path):
        if not path.is_file():
            self._send_json({"error": "文件不存在"}, status=404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send_bytes(path.read_bytes(), ctype)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求体不是合法 JSON")

    # ---------------- 分发 ----------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        try:
            self._route_get(path, qs)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": f"{type(e).__name__}: {e}"}, status=400)

    def do_POST(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        try:
            body = self._read_body()
            self._route_post(path, qs, body)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": f"{type(e).__name__}: {e}"}, status=400)

    # ---------------- GET 路由 ----------------
    def _route_get(self, path, qs):
        if path == "/api/health":
            _cleanup_expired()
            self._send_json({"ok": True, "version": VERSION, "backends": detect_backends()})
            return
        if path == "/api/config":
            s = get_settings()
            data = getattr(s, "data", getattr(s, "_data", {}))
            self._send_json({
                "output_mode": data.get("output_mode", "auto"),
                "highlight_filled": data.get("highlight_filled", False),
                "highlight_color": data.get("highlight_color", ""),
                "auto_convert_legacy": data.get("auto_convert_legacy", True),
                "filename_template": data.get("filename_template", ""),
            })
            return
        if path == "/api/template/list":
            d = _session_dir(_first(qs, "session_id"))
            files = []
            for p in sorted((d / "templates").iterdir()):
                if p.is_file():
                    specs = extract_template_variable_specs(str(p))
                    files.append({
                        "file": p.name,
                        "variables": [{"name": n, "optional": bool(o)} for n, o in specs],
                    })
            self._send_json({"templates": files})
            return
        if path == "/api/legacy/backends":
            self._send_json(detect_backends())
            return
        if path == "/api/legacy/download":
            d = _session_dir(_first(qs, "session_id"))
            p = d / "converted" / _safe_name(_first(qs, "name"))
            if not p.is_file():
                self._send_json({"error": "文件不存在"}, status=404)
                return
            self._send_bytes(p.read_bytes(), "application/octet-stream", extra_headers={
                "Content-Disposition": 'attachment; filename="%s"' % p.name.encode("ascii", "ignore").decode() or "converted"
            })
            return
        if path == "/" or path == "/index.html":
            self._send_file(STATIC_DIR / "index.html")
            return
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            # 防目录穿越
            target = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
                self._send_json({"error": "非法路径"}, status=403)
                return
            self._send_file(target)
            return
        self._send_json({"error": "未知的 GET 路径: " + path}, status=404)

    # ---------------- POST 路由 ----------------
    def _route_post(self, path, qs, body):
        if path == "/api/session":
            self._send_json({"session_id": _new_session()})
            return
        if path == "/api/template/variables":
            sid = _new_session()
            d = _session_dir(sid)
            p = _save_b64(d / "templates", body.get("filename", "file"), body.get("content_b64", ""))
            specs = extract_template_variable_specs(str(p))
            self._send_json({
                "session_id": sid, "file": p.name,
                "variables": [{"name": n, "optional": bool(o)} for n, o in specs],
            })
            return
        if path == "/api/template/add":
            d = _session_dir(body.get("session_id", ""))
            p = _save_b64(d / "templates", body.get("filename", "file"), body.get("content_b64", ""))
            specs = extract_template_variable_specs(str(p))
            self._send_json({
                "file": p.name,
                "variables": [{"name": n, "optional": bool(o)} for n, o in specs],
            })
            return
        if path == "/api/parse":
            text = body.get("text", "")
            business = body.get("business", "")
            parser = SmartParser(business_name=business)
            result = parser.parse(text)
            out = result.to_dict()
            out["rule_errors"] = getattr(parser, "rule_errors", [])
            self._send_json(out)
            return
        if path == "/api/evaluate":
            expr = str(body.get("expression", "")).strip()
            variables = body.get("variables", {}) or {}
            if expr.startswith("{{") and expr.endswith("}}"):
                expr = expr[2:-2].strip()
            self._send_json({"expression": expr, "value": eval_expression(expr, variables)})
            return
        if path == "/api/filename":
            tpl = str(body.get("template", ""))
            variables = body.get("variables", {}) or {}
            ctx = builtin_context()
            ctx.update({k: v for k, v in variables.items()})
            name = render_filename(tpl, ctx, template_rel_path=body.get("template_rel_path", ""))
            self._send_json({"filename": name})
            return
        if path == "/api/table/import":
            d = _session_dir(body.get("session_id", ""))
            p = _save_b64(d / "data", body.get("filename", "file"), body.get("content_b64", ""))
            header, rows, kind, warnings = read_table_file(str(p))
            self._send_json({"file": p.name, "header": header, "rows": rows,
                             "kind": kind, "warnings": warnings})
            return
        if path == "/api/generate":
            self._handle_generate(body)
            return
        if path == "/api/legacy/convert":
            d = _session_dir(body.get("session_id", ""))
            conv_dir = d / "converted"
            outcomes = []
            for item in body.get("files", []):
                src = _save_b64(conv_dir, item.get("filename", "file"), item.get("content_b64", ""))
                ext = src.suffix.lower()
                if ext not in (".doc", ".xls"):
                    outcomes.append({"source": src.name, "ok": False,
                                     "message": "只支持 .doc / .xls"})
                    continue
                target = src.with_suffix(".docx" if ext == ".doc" else ".xlsx")
                results = convert_all([{
                    "path": str(src), "ext": ext, "business": "",
                    "target": str(target), "target_exists": False,
                }])
                for o in results:
                    outcomes.append({"source": src.name, "ok": o.ok, "message": o.message,
                                     "target": os.path.basename(o.target) if o.ok else ""})
            self._send_json({"outcomes": outcomes})
            return
        self._send_json({"error": "未知的 POST 路径: " + path}, status=404)

    # ---------------- 生成 ----------------
    def _handle_generate(self, body):
        sid = body.get("session_id", "")
        d = _session_dir(sid)
        rows = body.get("rows", []) or []
        templates = body.get("template_files", []) or []
        if not rows:
            raise ValueError("没有可生成的数据行")
        if not templates:
            raise ValueError("请先上传模板")

        name_template = str(body.get("name_template", "") or "")
        name_field = str(body.get("name_field", "") or "")
        highlight = body.get("highlight_color")
        shrink = bool(body.get("shrink_font", True))
        out_mode = str(body.get("output_mode", "flat") or "flat")

        out_root = d / "out"
        for item in out_root.iterdir():
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)

        report = GenerateReport()
        report.people_count = len(rows)
        used_names = set()
        for idx, row in enumerate(rows, 1):
            variables = {str(k): ("" if v is None else str(v)) for k, v in row.items()}
            if name_template:
                ctx = builtin_context()
                ctx.update(variables)
                try:
                    base = render_filename(name_template, ctx, template_rel_path="")
                except Exception:
                    base = f"第{idx}行"
            else:
                base = str(variables.get(name_field, "")) or f"第{idx}行"
            base = re.sub(r'[\\/:*?"<>|]', "_", base).strip() or f"第{idx}行"

            for tpl_name in templates:
                tpl_path = d / "templates" / _safe_name(tpl_name)
                if not tpl_path.exists():
                    report.add_item(base, error="模板不存在", kind="generate")
                    continue
                ext = tpl_path.suffix
                if out_mode == "folder":
                    sub = out_root / base
                    sub.mkdir(parents=True, exist_ok=True)
                    dest = sub / f"{base}{ext}"
                else:
                    dest = out_root / f"{base}{ext}"
                key = str(dest.relative_to(out_root))
                if key in used_names:
                    stem, n = dest.stem, 2
                    while f"{stem}_{n}{ext}" in used_names:
                        n += 1
                    dest = dest.with_name(f"{stem}_{n}{ext}")
                    key = str(dest.relative_to(out_root))
                used_names.add(key)
                try:
                    log = []
                    render_document(str(tpl_path), str(dest), variables,
                                    shrink_overflow_font=shrink, layout_log=log,
                                    highlight_color=highlight)
                    report.add_item(dest.name, path=str(dest.relative_to(out_root)))
                except Exception as e:
                    report.add_item(dest.name, error=str(e), kind="generate")
        report.output_dir = str(out_root)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(out_root.rglob("*")):
                if p.is_file():
                    z.write(p, str(p.relative_to(out_root)))

        summary = {
            "success": len(report.success),
            "gen_failures": len(report.gen_failures),
            "write_failures": len(report.write_failures),
            "items": [
                {"name": i.name, "path": i.path, "error": i.error, "kind": i.kind}
                for i in (report.success + report.gen_failures + report.write_failures)
            ],
        }
        # HTTP header 必须是纯 ASCII，用 ensure_ascii=True 让中文转义
        report_header = json.dumps(summary, ensure_ascii=True)
        self._send_bytes(buf.getvalue(), "application/zip", extra_headers={
            "Content-Disposition": 'attachment; filename="DocFill-results.zip"',
            "X-Report": report_header,
        })


def _first(qs, key, default=""):
    vals = qs.get(key)
    return vals[0] if vals else default


def main():
    port = int(os.environ.get("DOCELL_PORT", os.environ.get("FILL_PORT", "8765")))
    host = "127.0.0.1"
    _cleanup_expired()
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"{APP_TITLE} 启动：http://{host}:{port}")
    print("按 Ctrl+C 停止服务")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
