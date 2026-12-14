"""
网页版界面状态（服务端持久化）
================================
目前存放「最近使用过的模板」：生成成功后记一条，供模板区顶部的最近快捷条使用。

为什么不放浏览器 localStorage：
  * 内网共享时多个同事共用一台主机的同一份模板与输出，最近使用按工作区记录更符合直觉；
  * 换浏览器 / 清缓存后仍保留；
  * 不涉及敏感数据（只有业务名与模板文件名），与 webapp.json 分开存放互不影响。

本模块只用标准库，无第三方依赖。
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Dict, List

from webapp import workspace as ws

CONFIG_PATH = ws.CONFIG_DIR / "webapp_ui.json"
MAX_RECENT = 12

_lock = threading.RLock()


def _load() -> Dict:
    try:
        if CONFIG_PATH.is_file():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except (OSError, ValueError):
        pass
    return {}


def _save(data: Dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def list_recent() -> List[Dict]:
    """最近使用的模板，新的在前：[{business, file, at}]。"""
    with _lock:
        items = _load().get("recent") or []
    out: List[Dict] = []
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        business = str(it.get("business") or "").strip()
        filename = str(it.get("file") or "").strip()
        if not business or not filename:
            continue
        try:
            at = float(it.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        out.append({"business": business, "file": filename, "at": at})
    return out


def touch_recent(business: str, filename: str) -> None:
    """把某个模板提到最近列表最前（去重、最多 MAX_RECENT 条）。"""
    business = str(business or "").strip()
    filename = str(filename or "").strip()
    if not business or not filename:
        return
    with _lock:
        data = _load()
        items = [it for it in (data.get("recent") or []) if isinstance(it, dict)]
        items = [
            it for it in items
            if not (str(it.get("business") or "") == business
                    and str(it.get("file") or "") == filename)
        ]
        items.insert(0, {"business": business, "file": filename, "at": time.time()})
        data["recent"] = items[:MAX_RECENT]
        try:
            _save(data)
        except OSError:
            pass
