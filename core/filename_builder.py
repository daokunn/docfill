"""
输出文件名构建引擎（纯逻辑，不依赖 UI）。

把用户可定制的文件名模板渲染成实际文件名，例如：
    模板：期末成绩_{{姓名}}-{{公司名}}
    结果：期末成绩_张三-某某公司.docx

设计要点：
  - {{...}} 里的内容与「变量自动计算」走同一个引擎 core/expression.py，
    因此切片 {{身份证号[6:14]}}、substr/split/concat/replace/today()
    等全部函数都能用，语法和变量表里的公式一模一样。
  - 除了业务变量，还提供一组内置变量：
      {{业务名}} {{客户名}} {{年月}} {{年}} {{月}} {{日}}
      {{日期}} {{模板名}} {{原文件名}} {{扩展名}}
  - 结果自动清理 filename 非法字符，避免生成失败或路径错乱。
  - 模板为空时退回「原文件名」，保证老用户行为不变。
"""

import datetime
import os
import re
from typing import Any, Dict, Optional

from core.expression import ExpressionError, evaluate
from core.scanner import VAR_PATTERN, split_optional_marker

# Windows / Linux 通用文件名非法字符
_ILLEGAL_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _clean(text: Any) -> str:
    """清理文件名：去非法字符、消除 .. 路径片段、压缩空白、去首尾空点与空格。"""
    value = _ILLEGAL_CHARS.sub("_", str(text if text is not None else ""))
    value = re.sub(r"\.{2,}", "_", value)  # 不允许出现 .. 片段，彻底杜绝目录穿越
    value = re.sub(r"\s+", " ", value).strip()
    value = value.strip(". ")
    return value


def builtin_context(business_name: str = "", template_rel_path: str = "",
                    customer_name: str = "") -> Dict[str, str]:
    """构造内置变量上下文。业务变量会在 render_filename 时叠加进去。"""
    today = datetime.date.today()
    stem = os.path.splitext(os.path.basename(template_rel_path or ""))[0]
    ext = os.path.splitext(template_rel_path or "")[1].lstrip(".")
    return {
        "业务名": str(business_name or ""),
        "客户名": str(customer_name or ""),
        "年月": today.strftime("%Y%m"),
        "年": str(today.year),
        "月": str(today.month),
        "日": str(today.day),
        "日期": today.strftime("%Y-%m-%d"),
        "模板名": stem,
        "原文件名": os.path.basename(template_rel_path or ""),
        "扩展名": ext,
    }


def _eval_piece(expr: str, context: Dict[str, Any]) -> str:
    """求值一段 {{...}} 表达式；失败时退回按变量名直查，再失败返回空。"""
    expr = str(expr or "").strip()
    if not expr:
        return ""
    try:
        result = evaluate(expr, context)
        return "" if result is None else str(result)
    except ExpressionError:
        # 容错：纯变量名（含 可选标记 ?）直接查表
        name, _optional = split_optional_marker(expr)
        value = context.get(name)
        return "" if value is None else str(value)
    except Exception:
        return ""


def render_filename(template: str, variables: Optional[Dict[str, Any]] = None,
                    business_name: str = "", template_rel_path: str = "",
                    customer_name: str = "", keep_extension: bool = True) -> str:
    """按模板渲染文件名（不含重复处理）。

    :param template: 文件名模板，如 "期末成绩_{{姓名}}-{{公司名}}"；
                     空串表示使用模板原文件名
    :param variables: 业务变量字典
    :param business_name: 业务名（内置变量）
    :param template_rel_path: 模板相对路径（提供 {{模板名}} 等）
    :param customer_name: 客户名（内置变量）
    :param keep_extension: 是否在结果后补上模板原扩展名
    :return: 清理后的文件名（含扩展名）
    """
    original = os.path.basename(template_rel_path or "")
    original_stem, original_ext = os.path.splitext(original)
    raw_template = str(template or "").strip()

    if not raw_template:
        return original

    context: Dict[str, Any] = dict(variables or {})
    context.update(builtin_context(business_name, template_rel_path, customer_name))

    def replacer(match: re.Match) -> str:
        expr = match.group(1) or match.group(2) or ""
        return _eval_piece(expr, context)

    rendered = VAR_PATTERN.sub(replacer, raw_template)
    stem = _clean(rendered)

    # 渲染为空（比如变量都没填）时退回原文件名，避免生成无名字的文件
    if not stem:
        stem = _clean(original_stem) or "未命名"

    if keep_extension and original_ext:
        return f"{stem}{original_ext}"
    return stem
