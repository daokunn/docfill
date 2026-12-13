"""填充值着色测试：默认不着色保持版式保护，着色时只染填入的值。"""

import zipfile

from docx import Document
from docx.shared import Pt
from lxml import etree
import openpyxl

from core.renderer import normalize_highlight_color, render_document

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _document_xml(path):
    with zipfile.ZipFile(path) as archive:
        return etree.fromstring(archive.read("word/document.xml"))


def _runs(root):
    return list(root.iter(f"{{{W}}}r"))


def _run_text(run):
    return "".join(t.text or "" for t in run.iter(f"{{{W}}}t"))


def _run_color(run):
    for rPr in run.iter(f"{{{W}}}rPr"):
        for color in rPr.findall(f"{{{W}}}color"):
            return color.get(f"{{{W}}}val")
    return None


def test_normalize_highlight_color():
    assert normalize_highlight_color("red") == "FF0000"
    assert normalize_highlight_color("#00ff00") == "00FF00"
    assert normalize_highlight_color(" 0000FF ") == "0000FF"
    assert normalize_highlight_color("orange") == "FFA500"
    assert normalize_highlight_color("瞎写") is None
    assert normalize_highlight_color("#12345") is None
    assert normalize_highlight_color(None) is None
    assert normalize_highlight_color("") is None


def test_docx_highlight_only_filled_value(tmp_path):
    template = tmp_path / "t.docx"
    output = tmp_path / "o.docx"
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph.add_run("姓名：")
    value = paragraph.add_run("{{姓名}}")
    value.bold = True
    value.font.size = Pt(14)
    paragraph.add_run("，请核对")
    doc.save(template)

    render_document(str(template), str(output),
                    {"姓名": "张三"}, highlight_color="FF0000")

    runs = _runs(_document_xml(output))
    text_color = {_run_text(run): _run_color(run) for run in runs}
    assert text_color.get("姓名：") is None
    assert text_color.get("张三") == "FF0000"
    assert text_color.get("，请核对") is None

    # 填充值仍保留原占位符的字号与加粗
    value_run = next(run for run in runs if _run_text(run) == "张三")
    rPr = value_run.find(f"{{{W}}}rPr")
    assert rPr.find(f"{{{W}}}b") is not None
    size = rPr.find(f"{{{W}}}sz")
    assert size is not None and size.get(f"{{{W}}}val") == "28"  # 14pt = 28 half-points


def test_docx_highlight_cross_run(tmp_path):
    template = tmp_path / "t.docx"
    output = tmp_path / "o.docx"
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph.add_run("手机号：")
    paragraph.add_run("{{")
    paragraph.add_run("手机号")
    paragraph.add_run("}}")
    paragraph.add_run(" 结束")
    doc.save(template)

    render_document(str(template), str(output),
                    {"手机号": "13812345678"}, highlight_color="0000FF")

    runs = _runs(_document_xml(output))
    text_color = {_run_text(run): _run_color(run) for run in runs}
    assert text_color.get("13812345678") == "0000FF"
    assert text_color.get("手机号：") is None
    assert text_color.get(" 结束") is None
    assert "".join(_run_text(run) for run in runs) == "手机号：13812345678 结束"


def test_docx_multiple_values_in_one_paragraph(tmp_path):
    template = tmp_path / "t.docx"
    output = tmp_path / "o.docx"
    doc = Document()
    doc.add_paragraph("{{甲}}和{{乙}}结束")
    doc.save(template)

    render_document(str(template), str(output),
                    {"甲": "甲值", "乙": "乙值"}, highlight_color="FF0000")

    runs = _runs(_document_xml(output))
    text_color = {_run_text(run): _run_color(run) for run in runs}
    assert text_color.get("甲值") == "FF0000"
    assert text_color.get("和") is None
    assert text_color.get("乙值") == "FF0000"
    assert text_color.get("结束") is None


def test_docx_default_no_highlight(tmp_path):
    template = tmp_path / "t.docx"
    output = tmp_path / "o.docx"
    doc = Document()
    doc.add_paragraph("姓名：{{姓名}}")
    doc.save(template)

    render_document(str(template), str(output), {"姓名": "张三"})

    assert all(_run_color(run) is None for run in _runs(_document_xml(output)))


def test_xlsx_highlight(tmp_path):
    template = tmp_path / "t.xlsx"
    output = tmp_path / "o.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "姓名：{{姓名}}"
    wb.save(template)

    render_document(str(template), str(output),
                    {"姓名": "张三"}, highlight_color="FF0000")

    wb2 = openpyxl.load_workbook(output)
    cell = wb2.active["A1"]
    assert cell.value == "姓名：张三"
    assert cell.font.color is not None
    assert cell.font.color.rgb.endswith("FF0000")


def test_xlsx_default_no_highlight(tmp_path):
    template = tmp_path / "t.xlsx"
    output = tmp_path / "o.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "姓名：{{姓名}}"
    wb.save(template)

    render_document(str(template), str(output), {"姓名": "张三"})

    wb2 = openpyxl.load_workbook(output)
    color = wb2.active["A1"].font.color
    # openpyxl 默认字体带主题色（type=theme），着色后才会变成 type=rgb
    assert color is None or color.type != "rgb"
