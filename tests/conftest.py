"""网页版测试夹具：在隔离目录里拉起真实 HTTP 服务。

隔离方式：设置 DOCFILL_APP_DIR，让 config/.docfill_state/templates/generated
全部落到临时目录，仓库保持干净。
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Api:
    """极简 HTTP 客户端：返回 (status, json|bytes)，不抛 4xx/5xx。"""

    def __init__(self, base: str, app_dir: Path):
        self.base = base.rstrip("/")
        self.app_dir = Path(app_dir)

    # ---------- 底层 ----------
    def _open(self, req: urllib.request.Request, timeout: float = 60):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    @staticmethod
    def _json(raw: bytes):
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {"_raw": raw.decode("utf-8", "replace")}

    # ---------- 对外 ----------
    def get(self, path: str):
        status, raw, _ = self._open(urllib.request.Request(self.base + path))
        return status, self._json(raw)

    def post(self, path: str, payload=None):
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        status, raw, _ = self._open(req)
        return status, self._json(raw)

    def post_raw(self, path: str, raw: bytes):
        req = urllib.request.Request(
            self.base + path, data=raw,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        status, body, _ = self._open(req)
        return status, self._json(body)

    def download(self, path: str):
        url = self.base + "/api/download?path=" + urllib.parse.quote(str(path), safe="")
        status, raw, headers = self._open(urllib.request.Request(url))
        return status, raw, headers

    # ---------- 组合 ----------
    def create_business(self, name: str) -> str:
        status, data = self.post("/api/business/create", {"name": name})
        assert status == 200, data
        return data["name"]

    def upload(self, business: str, filename: str, content: bytes):
        import base64

        return self.post("/api/template/upload", {
            "business": business, "filename": filename,
            "content_b64": base64.b64encode(content).decode("ascii"),
        })

    def generate_single(self, business: str, values: dict, **extra):
        payload = {"business": business, "values": values}
        payload.update(extra)
        return self.post("/api/generate/single", payload)


@pytest.fixture(scope="session")
def app_dir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("docfill_app")


@pytest.fixture(scope="session")
def api(app_dir):
    port = _free_port()
    log_path = app_dir / "server.log"
    log = open(log_path, "wb")
    env = os.environ.copy()
    env.update({
        "DOCFILL_APP_DIR": str(app_dir),
        "DOCELL_PORT": str(port),
        "PYTHONUNBUFFERED": "1",
    })
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "webapp" / "server.py")],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    ready = False
    deadline = time.time() + 25
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as r:
                if r.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.15)
    if not ready:
        proc.kill()
        proc.wait(timeout=5)
        log.close()
        text = log_path.read_text(encoding="utf-8", errors="replace")
        pytest.fail(f"测试服务未就绪（port={port}）\n{text[-4000:]}")

    yield Api(base, app_dir)

    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    log.close()
