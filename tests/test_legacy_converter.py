"""老格式转换测试：扫描、目标路径、重名、COM 失败降级；全程 mock，不依赖本机 Office。"""

import core.legacy_converter as lc
from core.legacy_converter import (
    ConvertOutcome,
    LegacyTemplate,
    OfficeConverter,
    convert_all,
    detect_backends,
    scan_legacy_templates,
)


class FakeDocument:
    def __init__(self, log, fail_saveas2=False):
        self.log = log
        self.fail_saveas2 = fail_saveas2

    def SaveAs2(self, path, FileFormat=None):
        self.log.append(("SaveAs2", path, FileFormat))
        if self.fail_saveas2:
            raise AttributeError("SaveAs2 not supported")

    def SaveAs(self, path, FileFormat=None):
        self.log.append(("SaveAs", path, FileFormat))

    def Close(self, flag):
        self.log.append(("Close", flag))


class FakeWorkbook:
    def __init__(self, log):
        self.log = log

    def SaveAs(self, path, FileFormat=None):
        self.log.append(("SaveAs", path, FileFormat))

    def Close(self, flag):
        self.log.append(("Close", flag))


class FakeWordApp:
    def __init__(self, doc):
        self.doc = doc
        self.Documents = self

    def Open(self, path, **kwargs):
        return self.doc

    def Quit(self):
        pass


class FakeExcelApp:
    def __init__(self, wb):
        self.wb = wb
        self.Workbooks = self

    def Open(self, path, **kwargs):
        return self.wb

    def Quit(self):
        pass


def _item(tmp_path, name="申请表.doc", ext=".doc", target_exists=False):
    source = tmp_path / name
    source.write_bytes(b"fake")
    return LegacyTemplate(
        path=str(source), ext=ext, business="测试业务",
        target=str(tmp_path / (name.rsplit(".", 1)[0] +
                               lc.TARGET_EXTENSION[ext])),
        target_exists=target_exists,
    )


def _converter(word=None, excel=None):
    conv = OfficeConverter(backends={"word": "fake", "excel": "fake"})
    conv._word = word
    conv._excel = excel
    return conv


def test_scan_finds_legacy_and_skips_new_and_temp(tmp_path):
    (tmp_path / "业务甲").mkdir()
    (tmp_path / "业务乙").mkdir()
    (tmp_path / "业务甲" / "申请表.doc").write_bytes(b"x")
    (tmp_path / "业务甲" / "名单.xls").write_bytes(b"x")
    (tmp_path / "业务甲" / "新版.docx").write_bytes(b"x")
    (tmp_path / "业务乙" / "~$临时.doc").write_bytes(b"x")

    found = scan_legacy_templates(str(tmp_path))

    names = {f.path.split("\\")[-1].split("/")[-1] for f in found}
    assert names == {"申请表.doc", "名单.xls"}
    assert all(f.business == "业务甲" for f in found)
    targets = {f.target.split("\\")[-1].split("/")[-1] for f in found}
    assert targets == {"申请表.docx", "名单.xlsx"}
    assert all(not f.target_exists for f in found)


def test_scan_detects_existing_target(tmp_path):
    (tmp_path / "申请表.doc").write_bytes(b"x")
    (tmp_path / "申请表.docx").write_bytes(b"x")

    found = scan_legacy_templates(str(tmp_path))

    assert len(found) == 1
    assert found[0].target_exists is True


def test_scan_empty_or_missing_root(tmp_path):
    assert scan_legacy_templates("") == []
    assert scan_legacy_templates(str(tmp_path / "不存在")) == []


def test_detect_backends_uses_registry(monkeypatch):
    monkeypatch.setattr(lc, "_progid_registered",
                        lambda progid: progid == "KWps.Application")
    assert detect_backends() == {"word": "KWps.Application", "excel": ""}


def test_convert_doc_success_and_keeps_source(tmp_path):
    log = []
    source = _item(tmp_path)
    result = _converter(word=FakeWordApp(FakeDocument(log))).convert(source)

    assert result.ok is True
    assert result.source == source.path
    assert log[0][0] == "SaveAs2"
    assert log[0][2] == 16
    assert log[1] == ("Close", False)
    assert (tmp_path / "申请表.doc").exists(), "原文件必须保留"


def test_convert_xls_success(tmp_path):
    log = []
    source = _item(tmp_path, "名单.xls", ".xls")
    result = _converter(excel=FakeExcelApp(FakeWorkbook(log))).convert(source)

    assert result.ok is True
    assert log[0][0] == "SaveAs"
    assert log[0][2] == 51


def test_convert_doc_falls_back_to_saveas(tmp_path):
    log = []
    source = _item(tmp_path)
    result = _converter(
        word=FakeWordApp(FakeDocument(log, fail_saveas2=True))).convert(source)

    assert result.ok is True
    assert [entry[0] for entry in log] == ["SaveAs2", "SaveAs", "Close"]


def test_convert_missing_backend_gives_clear_message(tmp_path):
    source = _item(tmp_path)
    result = _converter().convert(source)

    assert result.ok is False
    assert "Word/WPS 文字" in result.message
    assert "手动另存为" in result.message


def test_convert_existing_target_skips_unless_overwrite(tmp_path):
    source = _item(tmp_path, target_exists=True)
    log = []
    conv = _converter(word=FakeWordApp(FakeDocument(log)))

    skipped = conv.convert(source)
    assert skipped.ok is False
    assert "已存在" in skipped.message
    assert log == []

    done = conv.convert(source, overwrite=True)
    assert done.ok is True
    assert len(log) == 2


def test_convert_com_error_is_reported(tmp_path):
    class BrokenApp:
        class Documents:
            @staticmethod
            def Open(*args, **kwargs):
                raise RuntimeError("文件被占用")

    source = _item(tmp_path)
    result = _converter(word=BrokenApp()).convert(source)

    assert result.ok is False
    assert "文件被占用" in result.message


def test_convert_all_uses_injected_converter(tmp_path):
    items = [_item(tmp_path, "一.doc"), _item(tmp_path, "二.xls", ".xls")]
    outcomes = convert_all(items, converter=_converter())

    assert len(outcomes) == 2
    assert all(isinstance(item, ConvertOutcome) for item in outcomes)
    assert all(item.ok is False for item in outcomes)
