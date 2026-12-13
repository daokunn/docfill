"""老模板转换窗口：扫描模板目录里的 .doc/.xls，勾选后批量转成新格式。"""

import os
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.legacy_converter import (
    LegacyTemplate, convert_all, detect_backends, scan_legacy_templates,
)
from ui.style import current_style, current_theme, palette


class LegacyConvertDialog(QDialog):
    """批量转换老模板。原文件保留，只生成新格式副本。"""

    def __init__(self, template_root: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("转换老模板")
        self.resize(780, 480)
        self.setStyleSheet(current_style())
        self.template_root = template_root
        self.items: List[LegacyTemplate] = scan_legacy_templates(template_root)
        self.backends = detect_backends()
        self.converted_count = 0
        self._build_ui()

    def _build_ui(self) -> None:
        _p = palette(current_theme())
        layout = QVBoxLayout(self)

        note = QLabel(
            f"在模板文件夹里找到 <b>{len(self.items)}</b> 个老模板（.doc / .xls）。\n"
            "转换后会生成 .docx / .xlsx 新文件，<b>原文件一律保留</b>，不上传、不联网。")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{_p['text']}; padding:4px;")
        layout.addWidget(note)

        missing = []
        if any(i.ext == ".doc" for i in self.items) and not self.backends["word"]:
            missing.append("Word/WPS 文字")
        if any(i.ext == ".xls" for i in self.items) and not self.backends["excel"]:
            missing.append("Excel/WPS 表格")
        if missing:
            warn = QLabel("本机没装 " + "、".join(missing) + "，这类文件没法自动转换；"
                          "可以装 Office/WPS，或自己打开文件点【另存为】选新格式。")
            warn.setWordWrap(True)
            warn.setStyleSheet(
                f"background:{_p['warn_bg']}; color:{_p['warn']}; "
                "border-radius:6px; padding:8px;")
            layout.addWidget(warn)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["选", "业务", "原文件", "转换后", "状态"])
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        for item in self.items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Unchecked if item.target_exists else Qt.Checked)
            self.table.setItem(row, 0, check)
            self.table.setItem(row, 1, QTableWidgetItem(item.business))
            self.table.setItem(row, 2, QTableWidgetItem(os.path.basename(item.path)))
            self.table.setItem(row, 3, QTableWidgetItem(os.path.basename(item.target)))
            state = "已有新文件，默认不选" if item.target_exists else "待转换"
            self.table.setItem(row, 4, QTableWidgetItem(state))
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self._set_all(Qt.Checked))
        row.addWidget(btn_all)
        btn_none = QPushButton("全不选")
        btn_none.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        row.addWidget(btn_none)
        row.addStretch()

        self.btn_convert = QPushButton("开始转换")
        self.btn_convert.setObjectName("primary")
        self.btn_convert.clicked.connect(self._do_convert)
        can_convert = any(
            (i.ext == ".doc" and self.backends["word"]) or
            (i.ext == ".xls" and self.backends["excel"])
            for i in self.items
        )
        self.btn_convert.setEnabled(can_convert and bool(self.items))
        row.addWidget(self.btn_convert)

        btn_done = QPushButton("完成")
        btn_done.clicked.connect(self.accept)
        row.addWidget(btn_done)
        layout.addLayout(row)

    def _set_all(self, state: Qt.CheckState) -> None:
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(state)

    def _selected(self) -> List[LegacyTemplate]:
        return [
            self.items[row]
            for row in range(self.table.rowCount())
            if self.table.item(row, 0).checkState() == Qt.Checked
        ]

    def _do_convert(self) -> None:
        selected = self._selected()
        if not selected:
            QMessageBox.information(self, "提示", "请先勾选要转换的文件。")
            return
        answer = QMessageBox.question(
            self, "确认转换",
            f"将转换 {len(selected)} 个文件，原文件保留不动。\n"
            "转换时请暂时关掉正在打开这些模板的 Word / Excel。\n\n继续吗？")
        if answer != QMessageBox.Yes:
            return

        self.btn_convert.setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            outcomes = convert_all(selected)
            for outcome in outcomes:
                row = next(i for i, item in enumerate(self.items)
                           if item.path == outcome.source)
                text = "已转换" if outcome.ok else "失败：" + outcome.message
                state = QTableWidgetItem(text)
                if not outcome.ok:
                    state.setForeground(QBrush(palette(current_theme())["bad"]))
                self.table.setItem(row, 4, state)
            self.converted_count = sum(1 for o in outcomes if o.ok)
            failed = len(outcomes) - self.converted_count
            QMessageBox.information(
                self, "转换完成",
                f"成功 {self.converted_count} 个，失败 {failed} 个。\n\n"
                "新文件已放在原模板旁边，回到主界面会自动重新扫描。")
        finally:
            QApplication.restoreOverrideCursor()
            self.btn_convert.setEnabled(True)
