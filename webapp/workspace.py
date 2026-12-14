"""
网页版文件工作区（以文件为中心）
================================
和桌面端共享同一套本地目录约定，让两边的数据天然互通：

    <项目根>/                       = APP_DIR
    ├── config/                     设置 / 别名 / 识别规则 / 变量规则
    ├── .docfill_state/             名单 / 编号账本 / 历史 / 上次数据 / 校验规则
    ├── templates/                  模板根目录（业务 = 一级子文件夹）
    │   └── <业务名>/*.docx         上传的模板按业务落地为真实文件
    ├── generated/                  生成结果（与模板目录物理隔离）
    └── logs/                       操作日志

设计要点：
  1. 模板以真实文件落盘，直接复用 core.scanner.scan_businesses 得到业务/变量；
  2. 所有持久化状态走 core 模块的默认路径（APP_DIR/.docfill_state），网页与桌面互通；
  3. 对业务名/文件名做目录穿越防护；
  4. 路径都从 app_paths.APP_DIR 推导，源码与打包环境一致。
"""

import os
import re
import shutil
from pathlib import Path
from typing import List, Optional

from app_paths import APP_DIR

ROOT = Path(APP_DIR).resolve()
CONFIG_DIR = ROOT / "config"
STATE_DIR = ROOT / ".docfill_state"
TEMPLATES_DIR = ROOT / "templates"
# 注意：项目根的 output/ 是 Python 代码包（output/file_output.py 等），
# 不能复用为生成结果目录，否则会与 import 路径冲突。这里用独立目录。
OUTPUT_DIR = ROOT / "generated"
LOGS_DIR = ROOT / "logs"

# 老模板转换后的落地目录（转换结果作为可用模板）
CONVERTED_DIR = TEMPLATES_DIR / "_已转换"

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_name(name: str, default: str = "未命名") -> str:
    """清理用于文件/目录名的字符串，防目录穿越与非法字符。"""
    cleaned = _ILLEGAL.sub("_", str(name or "")).strip().strip(".")
    return cleaned or default


def ensure_dirs() -> None:
    """确保工作区各目录存在。"""
    for d in (CONFIG_DIR, STATE_DIR, TEMPLATES_DIR, OUTPUT_DIR, LOGS_DIR, CONVERTED_DIR):
        d.mkdir(parents=True, exist_ok=True)


def business_dir(business: str, create: bool = False) -> Path:
    """业务模板目录：templates/<业务名>。"""
    path = TEMPLATES_DIR / safe_name(business)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def list_business_names() -> List[str]:
    """列出所有业务名（templates 下的一级子目录，排除内部目录）。"""
    if not TEMPLATES_DIR.is_dir():
        return []
    skip = {CONVERTED_DIR.name}
    return sorted(
        d.name for d in TEMPLATES_DIR.iterdir()
        if d.is_dir() and d.name not in skip and not d.name.startswith(".")
    )


def create_business(name: str) -> str:
    """新建业务目录，返回实际业务名。"""
    safe = safe_name(name)
    if not safe or safe in ("_已转换",):
        raise ValueError("业务名无效")
    business_dir(safe, create=True)
    return safe


def delete_business(name: str) -> bool:
    """删除业务及其模板目录（不碰状态数据，避免误删名单/编号）。"""
    path = business_dir(name)
    if not path.is_dir() or path.parent != TEMPLATES_DIR:
        return False
    shutil.rmtree(path, ignore_errors=True)
    return True


def save_template(business: str, filename: str, content: bytes) -> str:
    """把上传的模板保存到业务目录，返回落盘文件名。"""
    d = business_dir(business, create=True)
    name = safe_name(filename, "模板.docx")
    path = d / name
    # 同名覆盖：桌面端模板是只读资源，网页上传同名即替换
    path.write_bytes(content)
    return name


def delete_template(business: str, filename: str) -> bool:
    """删除业务目录下的一个模板。"""
    path = business_dir(business) / safe_name(filename)
    try:
        resolved = path.resolve()
        if TEMPLATES_DIR.resolve() not in resolved.parents:
            return False
        if path.is_file():
            path.unlink()
            return True
    except OSError:
        return False
    return False


def template_path(business: str, filename: str) -> Optional[Path]:
    """取模板绝对路径；不存在或越界返回 None。"""
    path = business_dir(business) / safe_name(filename)
    try:
        if path.is_file() and TEMPLATES_DIR.resolve() in path.resolve().parents:
            return path
    except OSError:
        pass
    return None


def convert_dir_for(business: str) -> Path:
    """老模板转换结果目录（按业务分）。"""
    path = CONVERTED_DIR / safe_name(business)
    path.mkdir(parents=True, exist_ok=True)
    return path
