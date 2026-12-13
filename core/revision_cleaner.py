"""
Word 修订痕迹清理（保证填充后的文档可直接打印、合同有效）。

场景：上级发来的 .docx 开着「修订（track changes）」，程序往里填值后，
打印时审阅痕迹全冒出来，导致合同无效。本模块在渲染输出阶段做「接受全部修订」：

  - 删除 <w:del>/<w:moveFrom> 节点（含里面的文字）——被删的内容不该留存；
  - 对 <w:ins>/<w:moveTo> 节点去掉包裹标签、保留其子元素（即接受插入）；
  - 移除 <w:delText> 残留（改名为普通文本的情况）；
  - 删除格式修订记录 <w:rPrChange>/<w:pPrChange>/<w:tblPrChange>/...；
  - 删除批注范围与引用 <w:commentRangeStart/End>、<w:commentReference>，
    并从包中移除 comments.xml 及其关系；
  - 在 settings.xml 里移除 <w:trackRevisions/>，关闭修订记录开关。

全程基于 lxml 直接改 XML，不经过 python-docx，保持版式与字体不变。
纯逻辑模块，可独立测试。
"""

import re
from typing import List, Tuple

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _qn(ns: str, local: str) -> str:
    return f"{{{ns}}}{local}"


def _local_name(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.split("}")[-1] if "}" in tag else tag


# 这些标签是「删除类」修订：整节点连同内容一起删掉
_DELETE_TAGS = {
    "del", "moveFrom", "moveFromRangeStart", "moveFromRangeEnd",
}

# 这些标签是「插入/移动类」修订：去掉包裹、保留内部内容
_UNWRAP_TAGS = {
    "ins", "moveTo", "moveToRangeStart", "moveToRangeEnd",
}

# 格式变更记录：整节点删除
_CHANGE_TAGS = {
    "rPrChange", "pPrChange", "tblPrChange", "tblGridChange", "trPrChange",
    "tcPrChange", "sectPrChange", "numberingChange", "cellIns", "cellDel",
    "cellMerge", "customXmlInsRangeStart", "customXmlInsRangeEnd",
    "customXmlDelRangeStart", "customXmlDelRangeEnd",
    "customXmlMoveFromRangeStart", "customXmlMoveFromRangeEnd",
    "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd",
}

# 批注相关：整节点删除
_COMMENT_TAGS = {
    "commentRangeStart", "commentRangeEnd", "commentReference",
}


def clean_document_xml(data: bytes) -> Tuple[bytes, int]:
    """清理一个 Word XML 部分里的修订/批注痕迹。返回 (新字节, 清理处数)。"""
    try:
        from lxml import etree
    except ImportError:
        return data, 0
    try:
        root = etree.fromstring(data)
    except Exception:
        return data, 0

    count = 0

    # 1) 删除类节点：连同内容一起删
    for tag in sorted(_DELETE_TAGS | _CHANGE_TAGS | _COMMENT_TAGS):
        qn = _qn(_W, tag)
        for node in list(root.iter(qn)):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
                count += 1

    # 2) 插入/移动类节点：去包裹、保留内容，并把子元素按原位置插回
    for tag in sorted(_UNWRAP_TAGS):
        qn = _qn(_W, tag)
        for node in list(root.iter(qn)):
            parent = node.getparent()
            if parent is None:
                continue
            index = parent.index(node)
            children = list(node)
            for child in children:
                node.remove(child)
                parent.insert(index, child)
                index += 1
            parent.remove(node)
            count += 1

    # 3) delText 残留：改为普通 w:t
    del_text_qn = _qn(_W, "delText")
    for node in list(root.iter(del_text_qn)):
        node.tag = _qn(_W, "t")
        count += 1

    if count == 0:
        return data, 0

    try:
        out = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    except Exception:
        return data, 0
    return out, count


def clean_settings_xml(data: bytes) -> Tuple[bytes, bool]:
    """移除 settings.xml 里的 <w:trackRevisions/>，关闭修订记录。"""
    try:
        from lxml import etree
    except ImportError:
        return data, False
    try:
        root = etree.fromstring(data)
    except Exception:
        return data, False

    removed = False
    for node in list(root.iter(_qn(_W, "trackRevisions"))):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
            removed = True
    if not removed:
        return data, False
    try:
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), True
    except Exception:
        return data, False


def clean_package_entries(entries: List[Tuple[object, bytes]]) -> Tuple[List[Tuple[object, bytes]], List[str]]:
    """对整个 docx 包的所有条目做修订清理。

    :param entries: [(ZipInfo, bytes), ...]
    :return: (清理后的 entries, 说明列表)
    """
    notes: List[str] = []
    output: List[Tuple[object, bytes]] = []
    removed_names = set()

    for info, data in entries:
        name = info.filename

        # 批注文件：从包里移除
        if name == "word/comments.xml" or re.fullmatch(r"word/comments\d*\.xml", name):
            removed_names.add(name)
            notes.append(f"移除批注文件 {name}")
            continue

        # 正文 / 页眉页脚 / 脚注尾注：接受修订
        if name in ("word/document.xml", "word/settings.xml") or re.fullmatch(
                r"word/(header|footer)\d*\.xml", name) or name in (
                "word/footnotes.xml", "word/endnotes.xml"):
            if name == "word/settings.xml":
                new_data, changed = clean_settings_xml(data)
                if changed:
                    notes.append("关闭修订记录(trackRevisions)")
            else:
                new_data, changed = clean_document_xml(data)
                if changed:
                    notes.append(f"{name}：接受修订 {changed} 处")
            output.append((info, new_data))
            continue

        output.append((info, data))

    # 清理关系文件里指向 comments 的引用，避免 Word 报「文件损坏」
    if removed_names:
        cleaned_output = []
        for info, data in output:
            name = info.filename
            if name == "word/_rels/document.xml.rels":
                try:
                    from lxml import etree
                    root = etree.fromstring(data)
                    for rel in list(root):
                        target = str(rel.get("Target", ""))
                        if "comments" in target.lower():
                            root.remove(rel)
                    data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                    notes.append("清理批注关系引用")
                except Exception:
                    pass
            cleaned_output.append((info, data))
        output = cleaned_output

    # 清理 [Content_Types].xml 里 comments 的 Override 声明
    if removed_names:
        cleaned_output = []
        for info, data in output:
            name = info.filename
            if name == "[Content_Types].xml":
                try:
                    from lxml import etree
                    root = etree.fromstring(data)
                    for node in list(root):
                        part = str(node.get("PartName", ""))
                        if "comments" in part.lower():
                            root.remove(node)
                    data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                except Exception:
                    pass
            cleaned_output.append((info, data))
        output = cleaned_output

    return output, notes
