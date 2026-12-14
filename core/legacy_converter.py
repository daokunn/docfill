"""老格式模板转换：把 .doc / .xls 转成程序支持的 .docx / .xlsx。

设计取舍：
- 用本机已装的 Word/Excel（或 WPS）COM 转换，保真度最高，不增加安装包体积；
- 转换只生成新文件，原文件一律保留；
- 批量转换复用同一个 Office 实例，避免每份文件都重启一次；
- 没装 Office/WPS、文件被占用、目标重名，都给出明确结果，绝不假装成功。
"""

import os
import sys
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

LEGACY_EXTENSIONS = (".doc", ".xls")
TARGET_EXTENSION = {".doc": ".docx", ".xls": ".xlsx"}
WORD_PROGIDS = ("Word.Application", "KWps.Application")
EXCEL_PROGIDS = ("Excel.Application", "KET.Application")
WD_FORMAT_XML_DOCUMENT = 16  # wdFormatXMLDocument
XL_OPENXML_WORKBOOK = 51     # xlOpenXMLWorkbook


@dataclass
class LegacyTemplate:
    """一个待转换的老模板。"""
    path: str
    ext: str
    business: str
    target: str
    target_exists: bool


@dataclass
class ConvertOutcome:
    """单个文件的转换结果。"""
    source: str
    target: str
    ok: bool
    message: str = ""


def _progid_registered(progid: str) -> bool:
    """查注册表判断 COM 组件是否注册；不启动 Office 进程。

    winreg 只在 Windows 上存在。非 Windows 平台（如网页版跑在信创 Linux /
    macOS）直接返回 False，表示没有可用的 COM 转换组件，而不是让 import 失败。
    """
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + "\\CLSID")
        winreg.CloseKey(key)
        return True
    except (OSError, ImportError):
        return False


def detect_backends() -> Dict[str, str]:
    """返回本机可用的转换组件：{'word': ProgID 或 '', 'excel': ...}。"""
    word = next((p for p in WORD_PROGIDS if _progid_registered(p)), "")
    excel = next((p for p in EXCEL_PROGIDS if _progid_registered(p)), "")
    return {"word": word, "excel": excel}


def scan_legacy_templates(root_dir: str) -> List[LegacyTemplate]:
    """递归找出模板根目录下所有 .doc / .xls，跳过 Office 临时文件。"""
    root = os.path.abspath(str(root_dir or ""))
    if not root or not os.path.isdir(root):
        return []
    result: List[LegacyTemplate] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith("~$"):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in LEGACY_EXTENSIONS:
                continue
            path = os.path.join(current, name)
            target = os.path.splitext(path)[0] + TARGET_EXTENSION[ext]
            rel = os.path.relpath(current, root)
            business = "" if rel == "." else rel.split(os.sep)[0]
            result.append(LegacyTemplate(
                path=path, ext=ext, business=business,
                target=target, target_exists=os.path.exists(target)))
    result.sort(key=lambda item: (item.business, item.path))
    return result


class OfficeConverter:
    """批量转换老格式模板；用 with 语句确保 Office 进程被关闭。

    :param dispatch: 可选的 COM 创建函数，仅测试时注入 mock 使用
    :param backends: 可选的后端字典，仅测试时注入
    """

    def __init__(self, dispatch: Optional[Callable] = None,
                 backends: Optional[Dict[str, str]] = None):
        self._dispatch = dispatch
        self.backends = backends if backends is not None else detect_backends()
        self._word = None
        self._excel = None
        self._pythoncom = None
        self._initialized = False
        self.init_error: str = ""  # 环境初始化失败原因（如缺 pywin32），供上层展示

    def __enter__(self) -> "OfficeConverter":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def _create(self, progid: str):
        if not progid:
            return None
        try:
            if self._dispatch is not None:
                return self._dispatch(progid)
            import win32com.client
            return win32com.client.DispatchEx(progid)
        except Exception:
            return None

    def open(self) -> None:
        """启动 Word/Excel（或 WPS）；某个组件起不来不影响另一个。

        缺少 pywin32 / COM 初始化失败时不再抛异常，而是记到 init_error，
        让每个文件都拿到明确的失败原因，绝不中断调用方。
        """
        try:
            import pythoncom
        except ImportError:
            self.init_error = (
                "缺少 pywin32 组件（pythoncom），无法调用 Word/WPS 自动转换。"
                "可在程序目录执行 .venv\\Scripts\\python.exe -m pip install pywin32 安装")
            self.backends = {"word": "", "excel": ""}
            return
        except Exception as exc:
            self.init_error = f"COM 组件加载失败：{exc}"
            self.backends = {"word": "", "excel": ""}
            return
        self._pythoncom = pythoncom
        try:
            pythoncom.CoInitialize()
            self._initialized = True
        except Exception as exc:
            self.init_error = f"COM 初始化失败：{exc}"
            self.backends = {"word": "", "excel": ""}

        for key, candidates in (("word", WORD_PROGIDS), ("excel", EXCEL_PROGIDS)):
            progid = self.backends.get(key, "")
            if not progid:
                continue
            app = self._create(progid)
            if app is None:
                for alt in candidates:
                    if alt == progid:
                        continue
                    app = self._create(alt)
                    if app is not None:
                        progid = alt
                        break
            if app is None:
                self.backends[key] = ""
                continue
            self.backends[key] = progid
            try:
                app.Visible = False
                app.DisplayAlerts = 0
            except Exception:
                pass
            if key == "word":
                self._word = app
            else:
                self._excel = app

    def close(self) -> None:
        """关闭 Office 进程，释放 COM。"""
        for app in (self._word, self._excel):
            if app is None:
                continue
            try:
                app.Quit()
            except Exception:
                pass
        self._word = None
        self._excel = None
        if self._initialized and self._pythoncom is not None:
            try:
                self._pythoncom.CoUninitialize()
            except Exception:
                pass
            self._initialized = False

    def convert(self, item: LegacyTemplate, overwrite: bool = False) -> ConvertOutcome:
        """转换一个文件；原文件不删不动。"""
        is_word = item.ext == ".doc"
        app = self._word if is_word else self._excel
        label = "Word/WPS 文字" if is_word else "Excel/WPS 表格"
        if app is None:
            reason = self.init_error or (
                f"本机没有可用的{label}，请安装 Office/WPS，或手动另存为新格式")
            return ConvertOutcome(item.path, item.target, False, reason)
        if (item.target_exists or os.path.exists(item.target)) and not overwrite:
            return ConvertOutcome(item.path, item.target, False, "同名新文件已存在，已跳过")
        try:
            if is_word:
                doc = app.Documents.Open(
                    item.path, ReadOnly=True, AddToRecentFiles=False)
                try:
                    try:
                        doc.SaveAs2(item.target, FileFormat=WD_FORMAT_XML_DOCUMENT)
                    except Exception:
                        doc.SaveAs(item.target, FileFormat=WD_FORMAT_XML_DOCUMENT)
                finally:
                    doc.Close(False)
            else:
                wb = app.Workbooks.Open(item.path, ReadOnly=True, UpdateLinks=0)
                try:
                    wb.SaveAs(item.target, FileFormat=XL_OPENXML_WORKBOOK)
                finally:
                    wb.Close(False)
            return ConvertOutcome(item.path, item.target, True, "已转换")
        except Exception as exc:
            return ConvertOutcome(item.path, item.target, False, str(exc) or "转换失败")


def convert_all(items: List[LegacyTemplate], overwrite: bool = False,
                converter: Optional[OfficeConverter] = None) -> List[ConvertOutcome]:
    """批量转换；不传 converter 时自己管理 Office 实例。

    无论环境如何都返回与 items 一一对应的结果，绝不向外抛异常——
    某个文件失败只是结果里 ok=False，不影响其他文件，也不影响调用方继续工作。
    """
    if not items:
        return []
    if converter is not None:
        return [converter.convert(item, overwrite) for item in items]
    try:
        with OfficeConverter() as conv:
            return [conv.convert(item, overwrite) for item in items]
    except Exception as exc:
        # 兜底：连 Office 实例都没起来时，也逐个返回失败，不抛给调用方
        reason = f"自动转换环境异常：{exc}"
        return [ConvertOutcome(item.path, item.target, False, reason) for item in items]
