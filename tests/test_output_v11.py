"""v1.1 新功能测试：文件命名引擎、Word 修订清理、输出形态与防覆盖。

这些测试只依赖 lxml/openpyxl，不需要 PySide6，可在无界面环境运行。
"""

import os
import tempfile

from lxml import etree

from config.settings import DEFAULT_SETTINGS
from core.filename_builder import render_filename
from core.revision_cleaner import (
    clean_document_xml,
    clean_package_entries,
    clean_settings_xml,
)
from output.roster_export import merge_download_columns
from config.settings import get_settings
from output.file_output import OutputManager

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# ---------- 文件命名 ----------
def test_filename_plain_variable_and_text():
    got = render_filename(
        "期末成绩_{{姓名}}",
        {"姓名": "张三"},
        template_rel_path="模板.docx",
    )
    assert got == "期末成绩_张三.docx"


def test_filename_multi_var_custom_separator():
    got = render_filename(
        "{{姓名}}-{{公司名}}",
        {"姓名": "张三", "公司名": "某公司"},
        template_rel_path="模板.docx",
    )
    assert got == "张三-某公司.docx"


def test_filename_slice_expression():
    got = render_filename(
        "{{身份证号[6:14]}}_{{姓名}}",
        {"身份证号": "360700199001011234", "姓名": "张三"},
        template_rel_path="模板.docx",
    )
    assert got == "19900101_张三.docx"


def test_filename_builtin_vars():
    got = render_filename(
        "{{业务名}}_{{姓名}}_{{年月}}",
        {"姓名": "张三"},
        business_name="贷款",
        template_rel_path="模板.docx",
    )
    assert got.startswith("贷款_张三_")


def test_filename_empty_uses_original():
    got = render_filename("", {"姓名": "张三"}, template_rel_path="原表.docx")
    assert got == "原表.docx"


def test_filename_illegal_chars_cleaned():
    got = render_filename(
        "{{姓名}}/{{公司名}}",
        {"姓名": "张/三", "公司名": "A:B"},
        template_rel_path="模板.docx",
    )
    assert "/" not in got and ":" not in got


# ---------- Word 修订清理 ----------
def _doc_with_revisions():
    doc = etree.Element(W + "document")
    p = etree.SubElement(doc, W + "p")
    t = etree.SubElement(p, W + "t")
    t.text = "您好 "
    ins = etree.SubElement(p, W + "ins")
    r = etree.SubElement(ins, W + "r")
    tt = etree.SubElement(r, W + "t")
    tt.text = "张三"
    dele = etree.SubElement(p, W + "del")
    r2 = etree.SubElement(dele, W + "r")
    dt = etree.SubElement(r2, W + "delText")
    dt.text = "李四"
    return doc


def test_revision_clean_accept_insert_remove_delete():
    raw = etree.tostring(_doc_with_revisions(), xml_declaration=True,
                         encoding="UTF-8", standalone=True)
    new, count = clean_document_xml(raw)
    root = etree.fromstring(new)
    text = "".join(n.text or "" for n in root.iter(W + "t"))
    assert count >= 2
    assert "张三" in text          # 插入内容保留
    assert "李四" not in text       # 删除内容清除
    assert not list(root.iter(W + "ins"))
    assert not list(root.iter(W + "del"))
    assert not list(root.iter(W + "delText"))


def test_revision_clean_closes_track_changes():
    settings = etree.Element(W + "settings")
    etree.SubElement(settings, W + "trackRevisions")
    raw = etree.tostring(settings, xml_declaration=True, encoding="UTF-8", standalone=True)
    new, changed = clean_settings_xml(raw)
    assert changed
    assert not list(etree.fromstring(new).iter(W + "trackRevisions"))


def test_revision_clean_package_removes_comments():
    class FakeInfo:
        def __init__(self, name):
            self.filename = name

    doc_raw = etree.tostring(_doc_with_revisions(), xml_declaration=True,
                             encoding="UTF-8", standalone=True)
    entries = [
        (FakeInfo("word/document.xml"), doc_raw),
        (FakeInfo("word/comments.xml"), b"<comments/>"),
        (FakeInfo("word/_rels/document.xml.rels"),
         b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
         b'<Relationship Id="rId1" Target="comments.xml"/></Relationships>'),
    ]
    out, notes = clean_package_entries(entries)
    names = [info.filename for info, _ in out]
    assert "word/comments.xml" not in names
    assert any("批注" in n for n in notes)


# ---------- 批量下载列合并 ----------
def test_merge_download_columns_no_missing():
    cols, added, missing = merge_download_columns(
        ["姓名", "身份证号", "手机"],
        ["姓名", "备注"],  # 名单缺两个模板变量，另有一个手写列
    )
    assert cols == ["姓名", "身份证号", "手机", "备注"]
    assert "备注" in added
    assert "身份证号" in missing and "手机" in missing


# ---------- 配置默认值 ----------
def test_v11_defaults():
    assert DEFAULT_SETTINGS["highlight_filled"] is False
    assert DEFAULT_SETTINGS["output_mode"] == "auto"
    assert DEFAULT_SETTINGS["auto_convert_legacy"] is True
    assert DEFAULT_SETTINGS["log_keep_days"] == 30
    assert DEFAULT_SETTINGS["log_keep_count"] == 50


# ---------- 输出形态与防覆盖 ----------
def test_output_mode_decision_and_no_overwrite(monkeypatch):
    settings = get_settings()
    backup = dict(settings._data)
    try:
        settings._data.update({
            "output_root_dir": tempfile.mkdtemp(),
            "template_root_dir": "",
            "rename_strategy": "append_seq",
            "filename_template": "",
            "filename_template_by_business": {},
            "output_mode": "auto",
            "output_mode_by_business": {},
        })
        om = OutputManager()
        assert om.effective_output_mode("b", 1) == "flat"
        assert om.effective_output_mode("b", 2) == "folder"

        root = om.output_root
        args = {"姓名": "张三", "身份证号": "1234567890123456"}
        p1 = om.resolve_output_path("表.docx", root, args, business_name="b")
        p2 = om.resolve_output_path("表.docx", root, args, business_name="b")
        assert os.path.basename(p1) == "表.docx"
        assert os.path.basename(p2) == "表_1_3456.docx"
    finally:
        settings._data.clear()
        settings._data.update(backup)
