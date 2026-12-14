"""网页版测试用的文档/表格构造与读取工具。"""

import io
from typing import Iterable, List, Optional, Sequence

from docx import Document
from openpyxl import Workbook, load_workbook


def docx_bytes(paragraphs: Iterable[str], table: Optional[Sequence[Sequence[str]]] = None) -> bytes:
    """构造一个 docx：若干段落 + 可选表格（二维文本）。"""
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    if table:
        rows = [list(r) for r in table]
        if rows:
            tbl = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
            tbl.style = "Table Grid"
            for i, row in enumerate(rows):
                for j, val in enumerate(row):
                    tbl.cell(i, j).text = str(val)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def xlsx_bytes(rows: Sequence[Sequence[str]]) -> bytes:
    """构造一个 xlsx：第一行表头。"""
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append([str(c) for c in row])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def read_docx_text(path) -> str:
    """把 docx 段落与表格文字拼成一个字符串，便于断言。"""
    doc = Document(str(path))
    parts: List[str] = [p.text for p in doc.paragraphs]
    for tbl in doc.tables:
        for row in tbl.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def read_xlsx_text(path) -> str:
    wb = load_workbook(str(path), data_only=True)
    ws = wb.active
    parts = []
    for row in ws.iter_rows(values_only=True):
        parts.extend("" if v is None else str(v) for v in row)
    return "\n".join(parts)


def csv_bytes(header: Sequence[str], rows: Sequence[Sequence[str]], with_bom: bool = False) -> bytes:
    lines = [",".join(header)]
    lines.extend(",".join(str(c) for c in row) for row in rows)
    text = "\n".join(lines) + "\n"
    data = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if with_bom else data
