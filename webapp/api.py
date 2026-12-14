"""
网页版业务 API（以文件为中心）
==============================
全部复用桌面端 core/ 模块，不重写业务逻辑。服务端运行在本机，
因此可以直接读写本地文件、打开目录、发送打印任务。

路由约定：所有函数签名统一为 handle(body: dict, qs: dict) -> dict，
由 server.py 分发。返回 dict 即 JSON；需要下载文件走 server 的二进制通道。
"""

import datetime
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from app_paths import APP_DIR, APP_VERSION
from webapp import share, ui_state
from config.settings import get_settings
from core.scanner import (
    scan_businesses, ordered_variable_names, extract_template_variable_specs,
    BusinessInfo, TemplateInfo,
)
from core.variable_manager import VariableManager
from core.variable_groups import group_of, smart_order
from core.parser import SmartParser
from core.field_mapper import map_fields_to_template
from core.expression import evaluate as eval_expression, ExpressionError
from core.filename_builder import render_filename, builtin_context
from core.date_format import format_output_values
from core.preflight import collect_empty_variables, format_missing_section
from core.validator import collect_issues, load_document as load_validation_doc
from core.rule_store import load_user_rules, rules_for_business
from core.variable_rules import merged_rules as merged_variable_rules
from output.file_output import OutputManager, OutputError

from webapp import workspace as ws

settings = get_settings()

# 生成串行锁：保护编号账本与输出目录写探测（见 _do_generate）
_GENERATION_LOCK = threading.Lock()


def init_workspace_settings() -> None:
    """把工作区目录设为默认根目录（仅在用户尚未设置时，避免覆盖桌面端已有配置）。

    网页版以文件为中心：模板根 = templates/，输出根 = output/。
    这样生成无需用户先手动配置目录，开箱即用；同时与桌面端共享同一份设置。
    """
    changed = False
    if not str(settings.get("template_root_dir", "") or "").strip():
        settings.template_root_dir = str(ws.TEMPLATES_DIR)
        changed = True
    if not str(settings.get("output_root_dir", "") or "").strip():
        settings.output_root_dir = str(ws.OUTPUT_DIR)
        changed = True
    if changed:
        try:
            settings.save()
        except Exception:
            pass


# ---------------- 通用工具 ----------------

def _business(business_name: str) -> Optional[BusinessInfo]:
    """按名字取业务信息（实时扫描 templates 目录）。"""
    for b in scan_businesses(str(ws.TEMPLATES_DIR)):
        if b.name == business_name:
            return b
    return None


def _business_or_raise(business_name: str) -> BusinessInfo:
    b = _business(business_name)
    if b is None:
        raise ValueError(f"业务不存在：{business_name}")
    return b


def _var_names(business: BusinessInfo) -> List[str]:
    return ordered_variable_names(business, settings.get("variable_order", "smart"))


def _new_vm(business_name: str, business: Optional[BusinessInfo] = None) -> VariableManager:
    """按业务初始化变量管理器（含默认值、用户规则）。"""
    business = business or _business_or_raise(business_name)
    vm = VariableManager(
        business_name=business_name,
        strip_invisible=bool(settings.get("strip_invisible_chars", True)),
    )
    vm.init_from_template_vars(
        _var_names(business), business.optional_variables,
    )
    return vm


def _template_specs(business: BusinessInfo) -> List[Dict[str, Any]]:
    """模板列表 + 变量规格，供前端展示。"""
    out = []
    for t in business.templates:
        out.append({
            "file": t.name,
            "rel_path": t.rel_path,
            "error": t.error,
            "variables": [{"name": n, "optional": bool(o)} for n, o in
                          [(s[0], s[1]) for s in extract_template_variable_specs(t.path)]],
        })
    return out


def _all_variables(business: BusinessInfo) -> List[Dict[str, Any]]:
    """业务变量汇总（去重、带可选标记、分组）。"""
    specs: Dict[str, bool] = {}
    for t in business.templates:
        if t.error:
            continue
        for spec in extract_template_variable_specs(t.path):
            name, optional = spec
            if name not in specs or not optional:
                specs[name] = optional
    ordered = _var_names(business)
    result = []
    for name in ordered:
        if name in specs:
            result.append({
                "name": name,
                "optional": bool(specs[name]),
                "group": group_of(name),
            })
    return result


# ---------------- 业务与模板 ----------------

def businesses(body: dict, qs: dict) -> dict:
    ws.ensure_dirs()
    items = []
    for b in scan_businesses(str(ws.TEMPLATES_DIR)):
        # 跳过内部目录（老模板转换结果、隐藏目录）
        if b.name.startswith("_") or b.name.startswith("."):
            continue
        items.append({
            "name": b.name,
            "template_count": len([t for t in b.templates if not t.error]),
            "variable_count": len(b.variables),
            "variables": _all_variables(b),
        })
    return {"businesses": items, "templates_root": str(ws.TEMPLATES_DIR),
            "output_root": str(ws.OUTPUT_DIR)}


def create_business(body: dict, qs: dict) -> dict:
    name = ws.create_business(str(body.get("name", "")))
    return {"name": name, "ok": True}


def delete_business(body: dict, qs: dict) -> dict:
    name = str(body.get("name", "") or qs.get("name", [""])[0])
    return {"ok": ws.delete_business(name)}


def template_list(body: dict, qs: dict) -> dict:
    name = str(qs.get("business", [body.get("business", "")])[0])
    b = _business_or_raise(name)
    return {"business": name, "templates": _template_specs(b)}


# 全局模板索引缓存：键是模板目录文件快照（相对路径 + mtime_ns + size）
_INDEX_LOCK = threading.Lock()
_INDEX_CACHE: Dict[str, Any] = {"sig": None, "data": None}


def _templates_signature():
    root = ws.TEMPLATES_DIR
    entries = []
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            try:
                rel = str(p.relative_to(root)).replace("\\", "/")
            except ValueError:
                continue
            if p.is_dir():
                entries.append((rel + "/", 0, 0))
                continue
            if not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            entries.append((rel, st.st_mtime_ns, st.st_size))
    return tuple(entries)


def template_index(body: dict, qs: dict) -> dict:
    """全部业务的模板索引（含变量名与修改时间）+ 最近使用。

    前端模板搜索框 / 「全部业务」视图 / 最近快捷条都基于这个接口：
      * 一次返回全量索引，之后在前端本地即时过滤，敲字不请求后端；
      * 后端按模板目录文件快照缓存，目录没变时不重复解析 docx/xlsx。
    """
    ws.ensure_dirs()
    sig = _templates_signature()
    data = None
    with _INDEX_LOCK:
        if _INDEX_CACHE.get("sig") == sig and _INDEX_CACHE.get("data") is not None:
            data = _INDEX_CACHE["data"]
        else:
            businesses_summary = []
            templates = []
            for b in scan_businesses(str(ws.TEMPLATES_DIR)):
                # 与 businesses() 一致：跳过内部目录（_已转换、隐藏目录）
                if b.name.startswith("_") or b.name.startswith("."):
                    continue
                specs = _template_specs(b)
                businesses_summary.append({
                    "name": b.name,
                    "template_count": len([t for t in b.templates if not t.error]),
                    "variable_count": len(b.variables),
                })
                for t, spec in zip(b.templates, specs):
                    mtime = 0.0
                    try:
                        mtime = float(Path(t.path).stat().st_mtime)
                    except (OSError, TypeError, ValueError):
                        pass
                    templates.append({
                        "business": b.name,
                        "file": t.name,
                        "rel_path": t.rel_path,
                        "error": t.error,
                        "variables": [v["name"] for v in spec.get("variables", [])],
                        "mtime": mtime,
                    })
            data = {"businesses": businesses_summary, "templates": templates}
            _INDEX_CACHE["sig"] = sig
            _INDEX_CACHE["data"] = data

    # 最近使用：只保留仍存在的模板（删除模板/业务后自动消失）
    exists = {(t["business"], t["file"]) for t in data["templates"]}
    recent = [r for r in ui_state.list_recent() if (r["business"], r["file"]) in exists]
    return {"businesses": data["businesses"], "templates": data["templates"], "recent": recent}


def template_upload(body: dict, qs: dict) -> dict:
    """上传模板到业务目录。content_b64 由 server 层解码为 content(bytes)。"""
    business = str(body.get("business", ""))
    filename = str(body.get("filename", "模板.docx"))
    content = body.get("content")
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise ValueError("模板内容为空")
    safe = ws.save_template(business, filename, bytes(content))
    b = _business_or_raise(business)
    specs = []
    for t in b.templates:
        if t.name == safe:
            specs = [{"name": n, "optional": bool(o)} for n, o in
                     [(s[0], s[1]) for s in extract_template_variable_specs(t.path)]]
            break
    return {"business": business, "file": safe, "variables": specs}


def template_delete(body: dict, qs: dict) -> dict:
    business = str(body.get("business", ""))
    filename = str(body.get("file", ""))
    return {"ok": ws.delete_template(business, filename)}


def rename_variables(body: dict, qs: dict) -> dict:
    """统一变量名：改模板里的 {{旧名}} → {{新名}}，改前自动备份。"""
    from core.scanner import rename_variables_in_template
    from core.template_backup import backup_templates

    business = str(body.get("business", ""))
    name_map = {str(k): str(v) for k, v in (body.get("name_map") or {}).items() if k and v and k != v}
    if not name_map:
        return {"changed": 0, "backup": ""}
    b = _business_or_raise(business)
    targets = [t.path for t in b.templates if not t.error]

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = ws.STATE_DIR / "template_backups" / stamp
    backup_dir.mkdir(parents=True, exist_ok=True)
    for p in targets:
        try:
            shutil_copy(Path(p), backup_dir / Path(p).name)
        except OSError:
            pass

    changed = 0
    for p in targets:
        try:
            changed += rename_variables_in_template(p, name_map)
        except Exception:
            pass
    return {"changed": changed, "backup": str(backup_dir)}


def shutil_copy(src: Path, dst: Path) -> None:
    import shutil
    shutil.copy2(src, dst)


# ---------------- 变量表（单人模式核心） ----------------

def variables_state(body: dict, qs: dict) -> dict:
    """返回某业务的变量表初始状态：变量名、必填、值、默认值、公式、分组。

    前端据此渲染可逐格编辑的变量表；保存时把值字典回传 generate/save。
    """
    business = str(qs.get("business", [body.get("business", "")])[0])
    b = _business_or_raise(business)
    vm = _new_vm(business, b)

    # 载入用户规则，供前端展示默认值/公式来源
    rules = merged_variable_rules(business)
    rows = []
    for name, var in vm.variables.items():
        rule = rules.get(name, {})
        rows.append({
            "name": name,
            "value": var.value,
            "required": var.required,
            "optional": name in b.optional_variables,
            "group": group_of(name),
            "editable": var.kind != "aux" and var.rule_mode != "formula",
            "rule_mode": var.rule_mode,
            "rule_expr": var.rule_expr,
            "default_expr": var.default_expr,
            "kind": var.kind,
        })

    # 自动编号字段与下一个号码
    auto_cfg = settings.get("auto_number_fields", {}) or {}
    auto_numbers = {}
    if isinstance(auto_cfg, dict) and auto_cfg:
        from core.autonumber import AutoNumberBook
        book = AutoNumberBook(business)
        for field in auto_cfg:
            auto_numbers[field] = book.peek(str(field))

    return {
        "business": business,
        "variables": rows,
        "auto_numbers": auto_numbers,
        "template_count": len([t for t in b.templates if not t.error]),
        "has_last": bool(_load_last(business)),
    }


def _load_last(business: str) -> Dict[str, str]:
    from core.user_state import load_last_data
    try:
        return load_last_data(business)
    except Exception:
        return {}


def apply_last(body: dict, qs: dict) -> dict:
    """应用上次数据到变量表。"""
    business = str(body.get("business", ""))
    data = _load_last(business)
    return {"values": data}


def save_last(body: dict, qs: dict) -> dict:
    """保存当前值为"上次数据"（下一单前调用）。"""
    from core.user_state import save_last_data
    business = str(body.get("business", ""))
    values = {str(k): str(v or "") for k, v in (body.get("values") or {}).items()}
    try:
        save_last_data(business, values)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def preview_values(body: dict, qs: dict) -> dict:
    """试算：把当前值经过表达式/公式/日期格式化后的最终值算出来（不落盘）。"""
    business = str(body.get("business", ""))
    b = _business_or_raise(business)
    vm = _new_vm(business, b)
    for name, value in (body.get("values") or {}).items():
        vm.set_value(str(name), value)
    resolved = vm.get_output_values()
    return {"values": {k: str(v) for k, v in resolved.items()},
            "rule_errors": vm.rule_errors()}


def parse_text(body: dict, qs: dict) -> dict:
    """智能粘贴解析（单人/多人）。"""
    text = str(body.get("text", ""))
    business = str(body.get("business", ""))
    multi = bool(body.get("multi", False))
    parser = SmartParser(business_name=business)
    if multi:
        results = parser.parse_multi(text)
        out = []
        for r in results:
            d = r.to_dict()
            # 字段映射到模板变量
            vm_names = _var_names(_business(business)) if _business(business) else []
            if vm_names:
                mapped = map_fields_to_template(r.fields, vm_names)
                d["fields"] = [{
                    "field": f.field, "value": f.value, "label": f.label,
                    "conflict": f.conflict, "alternatives": f.alternatives,
                    "mapped_from": f.mapped_from, "in_template": f.in_template,
                } for f in mapped]
            out.append(d)
        return {"multi": True, "results": out, "rule_errors": parser.rule_errors}
    result = parser.parse(text)
    d = result.to_dict()
    b = _business(business)
    vm_names = _var_names(b) if b else []
    if vm_names:
        mapped = map_fields_to_template(result.fields, vm_names)
        d["fields"] = [{
            "field": f.field, "value": f.value, "label": f.label,
            "conflict": f.conflict, "alternatives": f.alternatives,
            "mapped_from": f.mapped_from, "in_template": f.in_template,
            "raw_value": f.raw_value,
        } for f in mapped]
    d["rule_errors"] = parser.rule_errors
    return {"multi": False, **d}


def evaluate_expr(body: dict, qs: dict) -> dict:
    expr = str(body.get("expression", "")).strip()
    variables = body.get("variables", {}) or {}
    if expr.startswith("{{") and expr.endswith("}}"):
        expr = expr[2:-2].strip()
    try:
        value = eval_expression(expr, variables)
        return {"expression": expr, "value": str(value), "ok": True}
    except Exception as e:
        return {"expression": expr, "value": "", "ok": False, "error": str(e)}


def filename_preview(body: dict, qs: dict) -> dict:
    tpl = str(body.get("template", ""))
    variables = body.get("variables", {}) or {}
    ctx = builtin_context(business_name=str(body.get("business", "")),
                          template_rel_path=str(body.get("template_rel_path", "")))
    ctx.update({k: v for k, v in variables.items()})
    try:
        return {"filename": render_filename(tpl, ctx,
                                            template_rel_path=body.get("template_rel_path", "")),
                "ok": True}
    except Exception as e:
        return {"filename": "", "ok": False, "error": str(e)}


def preflight_check(body: dict, qs: dict) -> dict:
    """生成前检查：空变量 + 校验问题。"""
    business = str(body.get("business", ""))
    values = {str(k): str(v or "") for k, v in (body.get("values") or {}).items()}
    b = _business_or_raise(business)
    empty = collect_empty_variables(b, values)
    issues = []
    if settings.get("validation_enabled", True):
        found = collect_issues(
            values, load_validation_doc(), business_name=business,
            enabled=True,
            use_builtin=bool(settings.get("validation_builtin_enabled", True)),
            variable_names=list(b.variables),
        )
        issues = [{"variable": i.variable, "value": i.value, "message": i.message}
                  for i in found]
    return {
        "empty": format_missing_section(empty),
        "empty_count": len(empty),
        "issues": issues,
        "summary": f"业务「{business}」有 {len(empty)} 个变量还没填（留空也能生成），{len(issues)} 个校验提醒。",
    }


# ---------------- 自动编号 ----------------

def number_state(body: dict, qs: dict) -> dict:
    business = str(qs.get("business", [body.get("business", "")])[0])
    cfg = settings.get("auto_number_fields", {}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    from core.autonumber import AutoNumberBook
    book = AutoNumberBook(business)
    fields = []
    for field, seed in cfg.items():
        f = str(field)
        book.configure(f, str(seed or ""))
        fields.append({
            "field": f, "seed": str(seed or ""),
            "current": book.current(f), "next": book.peek(f),
        })
    return {"business": business, "fields": fields,
            "manual_mode": settings.get("number_manual_mode", "once")}


def number_set_next(body: dict, qs: dict) -> dict:
    """改下一次使用的号码。"""
    business = str(body.get("business", ""))
    field = str(body.get("field", ""))
    value = str(body.get("value", ""))
    from core.autonumber import AutoNumberBook
    book = AutoNumberBook(business)
    book.set_next(field, value)
    return {"field": field, "next": book.peek(field)}


def number_rollback(body: dict, qs: dict) -> dict:
    """回收最后一个号码。"""
    business = str(body.get("business", ""))
    field = str(body.get("field", ""))
    from core.autonumber import AutoNumberBook
    book = AutoNumberBook(business)
    prev = book.rollback_one(field)
    return {"field": field, "next": book.peek(field), "rolled_back": prev}


# ---------------- 生成 ----------------

def _do_generate(business: str, rows: List[Dict[str, Any]], req: Dict[str, Any],
                 vm: Optional[VariableManager] = None,
                 manual_numbers: Optional[Dict[str, str]] = None,
                 skip_numbers: Optional[set] = None) -> Dict[str, Any]:
    """并发生成入口：编号账本与文件写入必须串行，避免重复发号。

    网页版可能同时收到多个生成请求（双击、两个标签页），而编号账本是
    “读-改-写”文件，必须加进程内互斥；单次生成本身很快，串行代价可接受。
    """
    with _GENERATION_LOCK:
        return _do_generate_unlocked(
            business, rows, req, vm=vm,
            manual_numbers=manual_numbers, skip_numbers=skip_numbers,
        )


def _do_generate_unlocked(business: str, rows: List[Dict[str, Any]], req: Dict[str, Any],
                          vm: Optional[VariableManager] = None,
                          manual_numbers: Optional[Dict[str, str]] = None,
                          skip_numbers: Optional[set] = None) -> Dict[str, Any]:
    """统一生成逻辑：一批变量字典 → 落盘文档 + 汇总报告。

    单人模式传 1 行；批量模式传 N 行。自动编号、重名策略、台账、
    打开/打印都在这里统一处理，与桌面端行为一致。
    """
    b = _business_or_raise(business)
    out_mgr = OutputManager()
    init_workspace_settings()
    usable = [t for t in b.templates if not t.error]
    if not usable:
        raise ValueError("业务下没有可用模板")

    out_mode = str(req.get("output_mode", "") or "")
    if out_mode not in ("flat", "folder"):
        out_mode = out_mgr.effective_output_mode(business, len(usable))
    flat = out_mode == "flat"

    highlight = None
    if req.get("highlight") and settings.get("highlight_filled", True):
        from core.renderer import normalize_highlight_color
        highlight = normalize_highlight_color(req.get("highlight"))

    shrink = bool(req.get("shrink_font", settings.get("shrink_overflow_font", True)))
    out_dir = out_mgr.get_output_dir(business, rows[0] if rows else {}, flat=flat)
    out_mgr.start_batch(business)
    out_mgr.cleanup_logs()
    logger = out_mgr.get_logger(out_dir)

    auto_cfg = settings.get("auto_number_fields", {}) or {}
    do_number = bool(auto_cfg) and not req.get("reuse_numbers", False)
    from core.autonumber import AutoNumberBook, resolve_manual
    book = AutoNumberBook(business) if do_number else None
    if book:
        for field, seed in auto_cfg.items():
            book.configure(str(field), str(seed or ""))
    number_mode = str(settings.get("number_manual_mode", "once") or "once")
    skip_numbers = skip_numbers or set()

    success = 0
    fail = 0
    generated_files: List[Dict[str, str]] = []
    items: List[Dict[str, Any]] = []
    all_resolved: List[Dict[str, str]] = []
    row_success: List[bool] = []

    for idx, row in enumerate(rows, 1):
        variables = {str(k): ("" if v is None else str(v)) for k, v in row.items()}
        previous: Dict[str, str] = {}
        # 解析表达式/公式/日期
        if vm is not None:
            for name, value in variables.items():
                vm.set_value(name, value)
            resolved = {k: str(v) for k, v in vm.get_output_values().items()}
        else:
            tmp_vm = _new_vm(business, b)
            for name, value in variables.items():
                tmp_vm.set_value(name, value)
            resolved = {k: str(v) for k, v in tmp_vm.get_output_values().items()}
            resolved.update({k: v for k, v in variables.items() if k not in resolved})

        # 自动编号：真正生成时才发号
        if book:
            for field in auto_cfg:
                field = str(field)
                if field in skip_numbers:
                    continue
                previous[field] = str((book.data.get(field) or {}).get("last") or "")
                manual_val = str((manual_numbers or {}).get(field, "") or "")
                number = resolve_manual(book, field, manual_val, number_mode)
                if number:
                    resolved[field] = number

        all_resolved.append(resolved)
        row_ok = 0
        # 每行按自身客户名计算输出目录：folder 模式每人一个文件夹，flat 模式平铺
        try:
            row_dir = out_mgr.get_output_dir(business, resolved, flat=flat)
        except OutputError:
            row_dir = out_dir
        name_tpl = str(req.get("name_template", "") or "")
        for tmpl in usable:
            try:
                out_path = out_mgr.resolve_output_path(
                    tmpl.rel_path, row_dir, resolved, business_name=business,
                    name_template=name_tpl)
            except OutputError as e:
                items.append({"name": tmpl.name, "error": str(e), "kind": "write"})
                fail += 1
                continue
            if not out_path:
                continue
            try:
                layout_log: List[str] = []
                from core.renderer import render_document
                render_document(tmpl.path, out_path, resolved,
                                shrink_overflow_font=shrink, layout_log=layout_log,
                                highlight_color=highlight)
                try:
                    os.chmod(out_path, 0o644)
                except OSError:
                    pass
                generated_files.append({
                    "path": out_path, "template": tmpl.rel_path, "name": tmpl.name,
                })
                items.append({"name": os.path.basename(out_path), "path": out_path, "kind": "ok"})
                success += 1
                row_ok += 1
                logger.info(f"生成成功：{tmpl.name} -> {out_path}")
                for msg in layout_log:
                    logger.info(f"版式调整：{msg}")
            except Exception as e:
                items.append({"name": tmpl.name, "error": str(e), "kind": "generate"})
                fail += 1
                logger.error(f"生成失败 {tmpl.name}：{e}")

        if book and row_ok == 0 and previous:
            # 本行一份都没成功，回收编号避免断号
            for field, last in previous.items():
                book.rollback(field, last)
        row_success.append(row_ok > 0)

    logger.info(f"===== 生成完成：成功 {success}，失败 {fail} =====")
    out_mgr.reset_logger()

    # 移交清单台账
    ledger = ""
    ledger_error = ""
    if settings.get("handover_enabled", True) and all_resolved:
        try:
            from output.handover_ledger import append_batch
            ledger_path_str, added, updated, unmatched = append_batch(
                out_dir, business, all_resolved,
                template_path=str(settings.get("handover_template", "") or ""),
                dedup_field=str(settings.get("handover_dedup_field", "姓名") or "姓名"),
            )
            ledger = ledger_path_str
            if unmatched:
                ledger_error = "台账未匹配列：" + "、".join(unmatched)
        except Exception as e:
            ledger_error = str(e)

    # 历史 + 上次数据
    if success:
        try:
            from core.history_store import append_history
            for resolved in all_resolved:
                append_history(business, resolved, output_dir=out_dir)
        except Exception:
            pass
        # 最近使用模板：按本次成功生成的模板记录（去重）
        try:
            touched = []
            for g in generated_files:
                nm = str(g.get("name") or "")
                if nm and nm not in touched:
                    touched.append(nm)
            for nm in touched:
                ui_state.touch_recent(business, nm)
        except Exception:
            pass

    # 打开文件夹 / 打开生成文件 / 打印（仅当调用方明确要求；网页版默认交给前端按钮）
    open_note = ""
    if success and req.get("auto_open", False):
        try:
            from core.platform_open import open_folder
            open_folder(out_dir)
        except Exception:
            pass
        if settings.get("open_generated_files", False):
            try:
                from core.open_print import open_files, print_files
                targets = []
                seen = set()
                for g in generated_files:
                    if g["path"] not in seen:
                        seen.add(g["path"])
                        targets.append(g["path"])
                mode = str(settings.get("open_files_mode", "all") or "all")
                if mode == "first":
                    targets = targets[:1]
                if settings.get("auto_print_after_open", False):
                    print_files(targets,
                                copies=int(settings.get("print_copies", 1) or 1),
                                printer=str(settings.get("printer_name", "") or ""))
                opened, failed = open_files(targets)
                open_note = f"已打开 {opened} 个文件" + (f"，{failed} 个失败" if failed else "")
            except Exception as e:
                open_note = f"打开/打印失败：{e}"

    return {
        "business": business,
        "success": success,
        "fail": fail,
        "output_dir": out_dir,
        "items": items,
        "ledger": ledger,
        "ledger_error": ledger_error,
        "open_note": open_note,
        "numbers": {f: book.peek(f) for f in (auto_cfg or {})} if book else {},
        "resolved_rows": all_resolved,
        "row_success": row_success,
    }


def generate_single(body: dict, qs: dict) -> dict:
    business = str(body.get("business", ""))
    values = {str(k): ("" if v is None else str(v)) for k, v in (body.get("values") or {}).items()}
    b = _business_or_raise(business)
    vm = _new_vm(business, b)
    for name, value in values.items():
        vm.set_value(name, value)

    # 生成前检查（非空校验与校验问题由前端先确认，这里仍记录）
    resolved = {k: str(v) for k, v in vm.get_output_values().items()}

    result = _do_generate(
        business, [values], body,
        vm=vm,
        manual_numbers=body.get("manual_numbers") or {},
        skip_numbers=set(body.get("skip_numbers") or []),
    )
    # 用真正写入文档的解析值（含自动编号），而不是发号前算的
    rows = result.get("resolved_rows") or []
    result["resolved_values"] = rows[0] if rows else resolved
    # 生成成功后保存为上次数据
    if settings.get("clear_after_generate", False):
        try:
            from core.user_state import clear_last_data
            clear_last_data(business)
        except Exception:
            pass
    else:
        try:
            from core.user_state import save_last_data
            save_last_data(business, values)
        except Exception:
            pass
    return result


def next_case(body: dict, qs: dict) -> dict:
    """下一单：保存当前值到历史语境后清空（真正清空由前端完成）。"""
    return {"ok": True}


def open_folder(body: dict, qs: dict) -> dict:
    """打开本地输出目录（服务端在本机，有权限）。"""
    path = str(body.get("path", "") or qs.get("path", [""])[0])
    if not path or not os.path.isdir(path):
        raise ValueError("目录不存在")
    from core.platform_open import open_folder as _open
    ok = _open(path)
    return {"ok": ok, "path": path}


def open_files_api(body: dict, qs: dict) -> dict:
    """用本机默认程序打开生成的文件（服务端在本机，有权限）。"""
    files = [str(p) for p in (body.get("files") or [])]
    files = [p for p in files if os.path.isfile(p)]
    if not files:
        return {"ok": False, "opened": 0, "failed": 0, "error": "没有可打开的文件"}
    from core.open_print import open_files
    opened, failed = open_files(files)
    return {"ok": opened > 0, "opened": opened, "failed": failed}


def print_files_api(body: dict, qs: dict) -> dict:
    """打印本地文件（尽力而为）。"""
    files = [str(p) for p in (body.get("files") or [])]
    files = [p for p in files if os.path.isfile(p)]
    if not files:
        return {"ok": False, "printed": 0, "failed": 0, "error": "没有可打印的文件"}
    from core.open_print import print_files
    printed, failed = print_files(
        files, copies=int(body.get("copies", 1) or 1),
        printer=str(body.get("printer", "") or ""),
    )
    return {"ok": printed > 0, "printed": printed, "failed": failed}


# ---------------- 批量名单 ----------------

def _roster(business: str, storage_path: Optional[str] = None):
    from core.roster_batches import active_roster
    r = active_roster(business, storage_dir=str(ws.STATE_DIR))
    return r


# RosterRow 里不属于"数据列"的内部字段
_ROW_META = {"status", "generated_at", "output_dir", "_meta"}


def _row_to_dict(row) -> Dict[str, Any]:
    """RosterRow → 扁平字典（数据列 + status 等元信息）。

    RosterRow 把值存在 .values 里，to_dict 是嵌套结构；前端编辑需要扁平结构，
    这里拍平成 {列名: 值, ..., "status": ..., "generated_at": ...}。
    """
    values = dict(getattr(row, "values", None) or {})
    values["status"] = str(getattr(row, "status", "pending") or "pending")
    if getattr(row, "generated_at", ""):
        values["generated_at"] = row.generated_at
    if getattr(row, "output_dir", ""):
        values["output_dir"] = row.output_dir
    return values


def _make_row(flat: Dict[str, Any]):
    """扁平字典 → RosterRow。"""
    from core.roster import RosterRow
    values = {str(k): ("" if v is None else str(v))
              for k, v in (flat or {}).items() if k not in _ROW_META}
    return RosterRow(
        values,
        status=str(flat.get("status") or "pending"),
        generated_at=str(flat.get("generated_at") or ""),
        output_dir=str(flat.get("output_dir") or ""),
    )


def roster_state(body: dict, qs: dict) -> dict:
    """批量名单总览：批次列表 + 当前批次的行/列/状态。"""
    from core.roster_batches import (
        ensure_library, list_batches, get_active_batch, active_roster,
    )
    business = str(qs.get("business", [body.get("business", "")])[0])
    ensure_library(business, storage_dir=str(ws.STATE_DIR))
    batches = list_batches(business, storage_dir=str(ws.STATE_DIR))
    active = get_active_batch(business, storage_dir=str(ws.STATE_DIR))
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    _ensure_roster_columns(business, roster)
    rows = [_row_to_dict(r) for r in roster.rows]
    duplicates = roster.duplicate_keys()
    return {
        "business": business,
        "batches": batches,
        "active_batch": active,
        "columns": roster.columns,
        "key_field": roster.key_field,
        "rows": rows,
        "trash_count": len(roster.trash),
        "duplicates": {k: v for k, v in duplicates.items()},
        "load_error": roster.load_error,
    }


def batch_create(body: dict, qs: dict) -> dict:
    from core.roster_batches import create_batch
    business = str(body.get("business", ""))
    name = str(body.get("name", "新名单"))
    batch = create_batch(business, name, storage_dir=str(ws.STATE_DIR))
    return {"ok": True, "batch_id": batch.get("id", ""),
            "name": batch.get("name", name)}


def batch_rename(body: dict, qs: dict) -> dict:
    from core.roster_batches import rename_batch
    rename_batch(
        str(body.get("business", "")), str(body.get("batch_id", "")),
        str(body.get("name", "")), storage_dir=str(ws.STATE_DIR))
    return {"ok": True}


def batch_delete(body: dict, qs: dict) -> dict:
    from core.roster_batches import delete_batch
    ok = delete_batch(
        str(body.get("business", "")), str(body.get("batch_id", "")),
        storage_dir=str(ws.STATE_DIR))
    return {"ok": ok}


def batch_activate(body: dict, qs: dict) -> dict:
    from core.roster_batches import set_active_batch
    set_active_batch(
        str(body.get("business", "")), str(body.get("batch_id", "")),
        storage_dir=str(ws.STATE_DIR))
    return {"ok": True}


def roster_save_rows(body: dict, qs: dict) -> dict:
    """保存名单行（整表回写）。前端编辑后整体提交。"""
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    columns = [str(c) for c in (body.get("columns") or roster.columns)
               if str(c).strip() and str(c) not in _ROW_META]
    roster.columns = columns
    if body.get("key_field"):
        roster.set_key_field(str(body["key_field"]))
    roster.rows = [_make_row(item) for item in (body.get("rows") or [])]
    ok = roster.save()
    return {"ok": ok, "error": roster.load_error, "row_count": len(roster.rows),
            "rows": [_row_to_dict(r) for r in roster.rows], "columns": roster.columns}


def roster_add_row(body: dict, qs: dict) -> dict:
    """添加一条空行。确保模板变量都在列中（空名单也应有完整列）。"""
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    _ensure_roster_columns(business, roster)
    roster.add_row({})
    roster.save()
    return {"ok": True, "rows": [_row_to_dict(r) for r in roster.rows],
            "columns": roster.columns}


def _ensure_roster_columns(business: str, roster) -> None:
    """把业务模板变量并入名单列（只增不减，保留已有自定义列）。"""
    b = _business(business)
    if b is None:
        return
    names = _var_names(b)
    if names:
        roster.ensure_columns(names)


def roster_import(body: dict, qs: dict) -> dict:
    """导入名单宽表，复用 core.roster.merge_rows 按主键补空白格。"""
    from core.table_import import read_table_file, rows_to_dicts
    from core.roster_batches import active_roster
    from core.alias_mapper import get_alias_mapper

    business = str(body.get("business", ""))
    content = body.get("content")
    if not isinstance(content, (bytes, bytearray)):
        raise ValueError("文件内容为空")
    filename = str(body.get("filename", "名单.xlsx"))
    tmp = ws.STATE_DIR / ("_import_" + ws.safe_name(filename))
    tmp.write_bytes(bytes(content))
    try:
        header, rows, kind, warnings = read_table_file(str(tmp))
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    mapper = get_alias_mapper()
    header = [mapper.normalize(h) for h in header]
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    dicts = rows_to_dicts(header, rows)
    result = roster.merge_rows(
        dicts,
        match_field=str(body.get("match_field", "") or ""),
        overwrite_conflicts=bool(body.get("overwrite", False)),
    )
    roster.save()
    return {
        "ok": True, "kind": kind, "warnings": warnings, "header": header,
        "summary": result.summary(),
        "added": len(result.added), "updated": len(result.updated),
        "conflicts": len(result.conflicts), "ambiguous": len(result.ambiguous),
        "no_key": len(result.no_key), "new_columns": result.new_columns,
        "rows": [_row_to_dict(r) for r in roster.rows], "columns": roster.columns,
    }


def roster_add_rows(body: dict, qs: dict) -> dict:
    """把前端识别出的多行数据并入名单（按主键补空白格，不做覆盖）。"""
    business = str(body.get("business", ""))
    raw = body.get("rows") or []
    dicts = []
    for r in raw:
        if isinstance(r, dict):
            item = {str(k): ("" if v is None else str(v)) for k, v in r.items() if str(k)}
            if any(v.strip() for v in item.values()):
                dicts.append(item)
    if not dicts:
        raise ValueError("没有可加入的数据")
    roster = _roster(business)
    _ensure_roster_columns(business, roster)
    result = roster.merge_rows(
        dicts, match_field=str(body.get("match_field", "") or ""),
        overwrite_conflicts=False,
    )
    roster.save()
    return {
        "ok": True,
        "summary": result.summary(),
        "added": len(result.added), "updated": len(result.updated),
        "conflicts": len(result.conflicts), "ambiguous": len(result.ambiguous),
        "no_key": len(result.no_key), "new_columns": list(result.new_columns),
        "rows": [_row_to_dict(r) for r in roster.rows], "columns": roster.columns,
    }


def roster_export(body: dict, qs: dict) -> dict:
    """导出名单：xlsx 落盘返回下载路径，csv 返回文本。"""
    import csv
    import io
    from core.roster_batches import active_roster
    from output.roster_export import export_to_xlsx, export_to_csv, default_file_name

    business = str(body.get("business", ""))
    fmt = str(body.get("format", "csv"))
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(roster.columns)
        for row in roster.rows:
            d = row.to_dict().get("values", {}) if hasattr(row, "to_dict") else {}
            writer.writerow([d.get(c, "") for c in roster.columns])
        return {"format": "csv", "text": buf.getvalue(),
                "filename": f"名单_{business}.csv"}

    ws.ensure_dirs()
    name = default_file_name(business, "名单")
    path = ws.OUTPUT_DIR / name
    export_to_xlsx(roster, str(path), columns=roster.columns, include_status=True)
    return {"format": "xlsx", "path": str(path), "filename": name}


def roster_bulk_set(body: dict, qs: dict) -> dict:
    """批量设值：选中行/可见行/全部行，默认跳过已生成行。"""
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    column = str(body.get("column", "")).strip()
    value = str(body.get("value", ""))
    scope = str(body.get("scope", "all"))
    indices = set(int(i) for i in (body.get("indices") or []))
    skip_generated = bool(body.get("skip_generated", True))
    if not column:
        raise ValueError("请指定要填的列")
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    affected = 0
    for i, row in enumerate(roster.rows):
        if skip_generated and getattr(row, "status", "") == "generated":
            continue
        if scope in ("selected", "visible") and i not in indices:
            continue
        row.values[column] = value
        affected += 1
    roster.ensure_columns([column])
    roster.save()
    return {"ok": True, "affected": affected,
            "rows": [_row_to_dict(r) for r in roster.rows],
            "columns": roster.columns}


def roster_delete_rows(body: dict, qs: dict) -> dict:
    """删除行（进回收站，可恢复）。"""
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    indices = sorted((int(i) for i in (body.get("indices") or [])), reverse=True)
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    removed = 0
    for i in indices:
        if 0 <= i < len(roster.rows):
            row = roster.rows.pop(i)
            roster.trash.append({
                "row": row.to_dict(), "index": i,
                "deleted_at": datetime.datetime.now().isoformat(timespec="seconds"),
            })
            removed += 1
    roster.save()
    return {"ok": True, "removed": removed,
            "rows": [_row_to_dict(r) for r in roster.rows],
            "trash_count": len(roster.trash)}


def roster_trash(body: dict, qs: dict) -> dict:
    """回收站内容。"""
    from core.roster_batches import active_roster
    business = str(qs.get("business", [body.get("business", "")])[0])
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    items = []
    for i, item in enumerate(roster.trash):
        row = item.get("row", {})
        values = dict(row.get("values", {})) if isinstance(row, dict) else {}
        items.append({"index": i, "values": values,
                      "deleted_at": item.get("deleted_at", "")})
    return {"trash": items}


def roster_restore_trash(body: dict, qs: dict) -> dict:
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    idx = int(body.get("index", 0))
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    if 0 <= idx < len(roster.trash):
        item = roster.trash.pop(idx)
        row = item.get("row", {})
        values = row.get("values", {}) if isinstance(row, dict) else {}
        roster.add_row(values)
        roster.save()
    return {"ok": True, "rows": [_row_to_dict(r) for r in roster.rows],
            "trash_count": len(roster.trash)}


def roster_duplicate_row(body: dict, qs: dict) -> dict:
    """复制某行为新行（同单位只改姓名/证件的场景）。"""
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    idx = int(body.get("index", 0))
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))
    if 0 <= idx < len(roster.rows):
        values = dict(roster.rows[idx].values)
        roster.add_row(values)
        roster.save()
    return {"ok": True, "rows": [_row_to_dict(r) for r in roster.rows]}


def roster_generate(body: dict, qs: dict) -> dict:
    """批量生成：生成选中行或待补充行。"""
    from core.roster_batches import active_roster
    business = str(body.get("business", ""))
    scope = str(body.get("scope", "selected"))
    indices = [int(i) for i in (body.get("indices") or [])]
    roster = active_roster(business, storage_dir=str(ws.STATE_DIR))

    if scope == "selected":
        picked_idx = [i for i in indices if 0 <= i < len(roster.rows)]
    elif scope == "pending":
        picked_idx = [i for i, row in enumerate(roster.rows)
                      if getattr(row, "status", "") != "generated"]
    else:
        picked_idx = list(range(len(roster.rows)))
    if not picked_idx:
        raise ValueError("没有要生成的行")

    rows = [dict(roster.rows[i].values) for i in picked_idx]
    result = _do_generate(business, rows, body,
                          skip_numbers=set(body.get("skip_numbers") or []))

    # 按行成功标记状态
    row_success = result.get("row_success") or []
    for pos, i in enumerate(picked_idx):
        if pos < len(row_success) and row_success[pos]:
            roster.rows[i].status = "generated"
            if result.get("output_dir"):
                roster.rows[i].output_dir = result["output_dir"]
    roster.save()
    result["rows"] = [_row_to_dict(r) for r in roster.rows]
    return result


# ---------------- 设置 / 规则 / 工具 ----------------

def settings_get(body: dict, qs: dict) -> dict:
    data = getattr(settings, "data", getattr(settings, "_data", {}))
    return {"settings": dict(data)}


def settings_set(body: dict, qs: dict) -> dict:
    updates = body.get("settings") or {}
    if not isinstance(updates, dict):
        raise ValueError("设置格式错误")
    for key, value in updates.items():
        settings.set(key, value)
    settings.save()
    return {"ok": True}


def rules_get(body: dict, qs: dict) -> dict:
    kind = str(qs.get("kind", [body.get("kind", "all")])[0])
    out = {}
    if kind in ("all", "recognition"):
        out["recognition"] = load_user_rules()
    if kind in ("all", "validation"):
        out["validation"] = load_validation_doc()
    if kind in ("all", "variables"):
        out["variables"] = {
            "_file": "user_variable_rules.json",
            "data": _read_json(ws.CONFIG_DIR / "user_variable_rules.json", {}),
        }
    if kind in ("all", "aliases"):
        out["aliases"] = _read_json(ws.CONFIG_DIR / "aliases.json", {})
    return out


def rules_set(body: dict, qs: dict) -> dict:
    from core.rule_store import save_user_rules
    from core.validator import save_document as save_validation_doc
    kind = str(body.get("kind", ""))
    data = body.get("data")
    ok = False
    if kind == "recognition" and isinstance(data, list):
        ok = save_user_rules(data)
    elif kind == "validation" and isinstance(data, dict):
        ok = save_validation_doc(data)
    elif kind == "variables" and isinstance(data, dict):
        ok = _write_json(ws.CONFIG_DIR / "user_variable_rules.json", data)
    elif kind == "aliases" and isinstance(data, dict):
        ok = _write_json(ws.CONFIG_DIR / "aliases.json", data)
    else:
        raise ValueError("未知的规则类型")
    # 规则变更会影响 SmartParser，重新加载单例无效，但下次请求会新建 parser，故无需额外处理
    return {"ok": ok}


def _read_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write_json(path: Path, data) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def history_list(body: dict, qs: dict) -> dict:
    from core.history_store import load_history
    business = str(qs.get("business", [body.get("business", "")])[0])
    try:
        records = load_history(business)
    except Exception:
        records = []
    return {"business": business, "records": records}


def history_restore(body: dict, qs: dict) -> dict:
    """返回历史记录的变量值 + 锁定的编号（沿用原号）。"""
    business = str(body.get("business", ""))
    record_id = str(body.get("record_id", ""))
    from core.history_store import load_history
    records = load_history(business)
    for r in records:
        if str(r.get("id", "")) == record_id:
            values = dict(r.get("values", {}) or {})
            numbers = {k: v for k, v in (r.get("auto_numbers", {}) or {}).items() if str(v).strip()}
            return {"values": values, "numbers": numbers}
    raise ValueError("历史记录不存在")


def history_clear(body: dict, qs: dict) -> dict:
    from core.history_store import clear_history
    business = str(body.get("business", "") or "")
    n = clear_history(business if business else None)
    return {"ok": True, "cleared": n}


def config_backup(body: dict, qs: dict) -> dict:
    """导出配置包为本地 zip（返回路径，供下载）。"""
    from core.config_backup import create_backup, default_backup_name
    include_history = bool(body.get("include_history", False))
    dest_dir = ws.STATE_DIR / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / default_backup_name()
    count, _files = create_backup(str(ws.ROOT), str(dest), include_history=include_history)
    return {"ok": True, "path": str(dest), "filename": dest.name, "count": count}


def config_restore(body: dict, qs: dict) -> dict:
    """从配置包恢复（content 为 bytes）。"""
    from core.config_backup import restore_backup
    content = body.get("content")
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise ValueError("配置文件为空")
    tmp = ws.STATE_DIR / ("_config_" + ws.safe_name(str(body.get("filename", "config.zip"))))
    tmp.write_bytes(bytes(content))
    try:
        count, backup_path = restore_backup(str(ws.ROOT), str(tmp))
        # 恢复后立即重载，避免进程内单例仍用旧配置（页面刷新即可看到新设置）
        try:
            settings.reload()
        except Exception:
            pass
        return {"ok": True, "count": count, "backup": backup_path or ""}
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def legacy_backends(body: dict, qs: dict) -> dict:
    from core.legacy_converter import detect_backends
    return {"backends": detect_backends()}


def legacy_convert(body: dict, qs: dict) -> dict:
    """老模板转换：.doc/.xls → .docx/.xlsx，落到指定业务目录。"""
    from core.legacy_converter import convert_all, LegacyTemplate
    business = str(body.get("business", "") or "转换结果")
    outdir = ws.convert_dir_for(business)
    outcomes = []
    for item in (body.get("files") or []):
        content = item.get("content")
        filename = str(item.get("filename", "file"))
        if not isinstance(content, (bytes, bytearray)):
            continue
        ext = Path(filename).suffix.lower()
        if ext not in (".doc", ".xls"):
            outcomes.append({"source": filename, "ok": False, "message": "只支持 .doc / .xls"})
            continue
        src = outdir / ("_src_" + ws.safe_name(filename))
        src.write_bytes(bytes(content))
        target = outdir / (Path(ws.safe_name(filename)).stem + (".docx" if ext == ".doc" else ".xlsx"))
        results = convert_all([LegacyTemplate(
            path=str(src), ext=ext, business=business,
            target=str(target), target_exists=target.exists(),
        )])
        try:
            src.unlink(missing_ok=True)
        except OSError:
            pass
        for o in results:
            outcomes.append({
                "source": filename, "ok": bool(o.ok), "message": o.message,
                "target": os.path.basename(str(o.target)) if o.ok else "",
            })
    return {"outcomes": outcomes, "business": business}


# ---------------- 内网共享 ----------------

def share_state(body: dict, qs: dict) -> dict:
    """前端用来渲染地址栏、判断要不要弹登录框。"""
    ip = str(body.get("_ip") or "127.0.0.1")
    port = int(body.get("_port") or share.DEFAULT_PORT)
    return {"state": share.public_state(ip, port)}


def share_config(body: dict, qs: dict) -> dict:
    """修改共享设置：开关共享与改端口即时热切换监听，无需重启服务。"""
    ip = str(body.get("_ip") or "127.0.0.1")
    port_now = int(body.get("_port") or share.DEFAULT_PORT)
    cur = share.load()
    updates: Dict[str, Any] = {}

    if "share_mode" in body:
        updates["share_mode"] = bool(body.get("share_mode"))

    if "port" in body:
        try:
            port = int(body.get("port"))
        except (TypeError, ValueError):
            raise ValueError("端口必须是数字")
        if not 1 <= port <= 65535:
            raise ValueError("端口范围是 1-65535")
        updates["port"] = port

    if "allow_remote_host_actions" in body:
        updates["allow_remote_host_actions"] = bool(body.get("allow_remote_host_actions"))

    if "whitelist" in body:
        updates["whitelist"] = share.normalize_whitelist(body.get("whitelist"))

    if "password" in body:
        password = str(body.get("password") or "")
        if password and len(password) < 4:
            raise ValueError("口令至少 4 位")
        share.set_password(password)
        share.reset_tokens()

    share.save(updates)

    # 开关共享模式同样让旧 token 失效，避免"关了又开"期间别人还留着通行证
    if "share_mode" in updates:
        share.reset_tokens()

    # 监听地址/端口变了：同步等待监听循环完成热切换（一般 0.2s 内），
    # 失败会回滚并返回 bind_error，界面可据此提示。
    applied = True
    bind_error = ""
    rt = share.runtime()
    if "share_mode" in updates or "port" in updates:
        want_host, want_port = share.desired_binding()
        applied = share.wait_bound(want_host, want_port, timeout=3.5)
        rt = share.runtime()
        if not applied:
            bind_error = rt.get("error") or "监听地址切换超时，请查看终端日志"
            # 新地址绑不上（如端口被占用）：把监听相关配置回滚为原来的值，
            # 让配置与实际监听保持一致，界面显示仍然保持原设置。
            revert = {k: cur.get(k) for k in ("share_mode", "port") if k in updates}
            if revert:
                share.save(revert)
                share.wait_bound(*share.desired_binding(), timeout=1.5)
                rt = share.runtime()
    port_after = int(rt.get("port") or port_now) if rt.get("managed") else port_now

    return {
        "ok": True,
        "need_restart": False,
        "applied": bool(applied),
        "bind_error": bind_error,
        "restart_hint": "",
        "state": share.public_state(ip, port_after),
    }


def auth_login(body: dict, qs: dict) -> dict:
    ip = str(body.get("_ip") or "127.0.0.1")
    if not share.load().get("share_mode") or share.ip_allowed(ip):
        return {"ok": True, "token": "", "free": True}
    if not share.has_password():
        raise ValueError("主机尚未设置访问口令，请联系管理员")
    if not share.verify_password(str(body.get("password") or "")):
        raise ValueError("口令不正确")
    return {"ok": True, "token": share.issue_token()}


def download_bundle(body: dict, qs: dict) -> dict:
    """把本次生成的文件打成一个 zip，方便同事在内网直接下载。

    只接受 OUTPUT_DIR 内的真实文件，路径越界一律忽略。
    """
    import zipfile

    files = [str(f) for f in (body.get("files") or []) if f]
    if not files:
        raise ValueError("没有要打包的文件")

    root = ws.OUTPUT_DIR.resolve()
    picked = []
    for item in files:
        try:
            path = Path(item).resolve()
        except (OSError, ValueError):
            continue
        if path != root and root not in path.parents:
            continue
        if path.is_file():
            picked.append(path)
    if not picked:
        raise ValueError("没有可打包的文件（可能已被移走）")

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bundle_dir = ws.OUTPUT_DIR / "_下载"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    zip_path = bundle_dir / f"生成结果_{stamp}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        used = set()
        for path in picked:
            try:
                arc = str(path.relative_to(root))
            except ValueError:
                arc = path.name
            if arc in used:
                arc = f"{path.stem}_{len(used)}{path.suffix}"
            used.add(arc)
            zf.write(path, arcname=arc)
    return {"ok": True, "path": str(zip_path), "count": len(picked)}


def auth_logout(body: dict, qs: dict) -> dict:
    share.revoke_token(str(body.get("_token") or ""))
    return {"ok": True}


def health(body: dict, qs: dict) -> dict:
    from core.legacy_converter import detect_backends
    st = share.load()
    return {
        "ok": True, "version": APP_VERSION,
        "mode": "workspace",
        "share_mode": bool(st.get("share_mode")),
        "backends": detect_backends(),
        "templates_root": str(ws.TEMPLATES_DIR),
        "output_root": str(ws.OUTPUT_DIR),
    }
