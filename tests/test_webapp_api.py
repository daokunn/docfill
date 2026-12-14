"""DocFill 网页版 HTTP 接口回归测试。

覆盖：健康检查、业务/模板、变量与解析、单人生成（docx/xlsx）、
文件名与重名、自动编号、台账、历史、名单批次、设置/规则/备份、
路径安全、打开/打印降级、并发。
"""

import base64
import urllib.parse
from pathlib import Path

from tests.webapp_helpers import (
    csv_bytes, docx_bytes, read_docx_text, read_xlsx_text, xlsx_bytes,
)

DOCX_VARS = ["姓名", "身份证号", "激活日期", "档案号"]


def q(text: str) -> str:
    return urllib.parse.quote(str(text), safe="")


def _ok(status, data):
    assert status == 200, data
    return data


# ---------------------------------------------------------------- 基础

def test_health_and_roots(api, app_dir):
    status, data = api.get("/api/health")
    _ok(status, data)
    assert data["ok"] is True
    assert Path(data["templates_root"]).is_relative_to(app_dir)
    assert Path(data["output_root"]).is_relative_to(app_dir)
    assert isinstance(data["backends"], dict)


def test_index_and_static(api):
    status, data = api.get("/")
    assert status == 200
    html = data.get("_raw", "")
    assert "DocFill" in html and "批量名单" in html
    # 模板全局搜索区与共享即时生效文案
    assert 'id="tplSearch"' in html and 'data-scope="all"' in html
    assert "立即生效" in html and "需重启服务生效" not in html
    # v1.2.2：悬停解释、旧版本横幅、留空也能生成、设置项 ? 图标
    assert 'id="tipBox"' in html and 'id="staleBanner"' in html
    assert "留空也能生成" in html and "回车" in html
    assert 'class="tip-i"' in html and "data-tip=" in html
    assert "自动编号 &lt;" not in html and ">自动编号</span>" not in html  # 标签由前端按来源生成

    status, data = api.get("/static/style.css")
    assert status == 200
    css = data.get("_raw", "")
    assert ".result-panel" in css
    assert ".tip-box" in css and ".stale-banner" in css
    assert "tr:focus-within" in css and "input:focus" in css
    assert ".req .c-name::after" not in css, "不能再给变量名加必填星号"
    assert "white-space:nowrap" in css.split(".tag{", 1)[1].split("}", 1)[0]

    # 前端页面版本必须与后台版本一致，否则会出现“页面新、后台旧”的错配
    from app_paths import APP_VERSION
    status, data = api.get("/static/app.js")
    assert status == 200
    js = data.get("_raw", "")
    assert f"const UI_VERSION = '{APP_VERSION}'" in js
    assert "function moveVarFocus" in js and "staleBanner" in js
    assert "必填变量为空" not in js and "仍然生成？" not in js


def test_unknown_routes(api):
    assert api.get("/api/not-exist")[0] == 404
    assert api.post("/api/not-exist", {})[0] == 404


def test_malformed_json_returns_400(api):
    status, data = api.post_raw("/api/business/create", b"{not-json")
    assert status == 400
    assert "JSON" in data.get("error", "")


# ---------------------------------------------------------------- 业务

def test_business_lifecycle(api):
    name = api.create_business("T01基础")
    status, data = api.get("/api/businesses")
    _ok(status, data)
    names = [b["name"] for b in data["businesses"]]
    assert name in names

    status, data = api.post("/api/business/delete", {"name": name})
    _ok(status, data)
    assert data["ok"] is True
    _, data = api.get("/api/businesses")
    assert name not in [b["name"] for b in data["businesses"]]


def test_business_name_traversal_is_sanitized(api, app_dir):
    status, data = api.post("/api/business/create", {"name": "../../逃逸业务"})
    _ok(status, data)
    name = data["name"]
    assert "/" not in name and "\\" not in name
    assert (app_dir / "templates" / name).is_dir()
    assert not (app_dir.parent / "逃逸业务").exists()


def test_business_name_illegal_chars(api):
    status, data = api.post("/api/business/create", {"name": 'bad<>:"|?*名'})
    _ok(status, data)
    name = data["name"]
    assert not any(ch in name for ch in '<>:"|?*')


def test_missing_business_errors(api):
    status, data = api.get("/api/template/list?business=" + q("不存在的业务"))
    assert status == 400
    assert "业务不存在" in data.get("error", "")


# ---------------------------------------------------------------- 模板

def test_template_upload_docx_and_variables(api):
    api.create_business("T01基础")
    content = docx_bytes(
        ["姓名：{{姓名}}", "身份证号：{{身份证号}}", "激活日期：{{激活日期}}"],
        table=[["档案号", "{{档案号}}"]],
    )
    status, data = api.upload("T01基础", "回执单.docx", content)
    _ok(status, data)
    names = {v["name"] for v in data["variables"]}
    assert names == set(DOCX_VARS)

    status, data = api.get("/api/template/list?business=" + q("T01基础"))
    _ok(status, data)
    assert len(data["templates"]) == 1
    assert data["templates"][0]["error"] in (None, "")


def test_template_upload_xlsx(api):
    api.create_business("T02表格")
    content = xlsx_bytes([["姓名", "金额"], ["{{姓名}}", "{{金额}}"]])
    status, data = api.upload("T02表格", "明细.xlsx", content)
    _ok(status, data)
    assert {v["name"] for v in data["variables"]} == {"姓名", "金额"}


def test_template_overwrite_same_name(api):
    api.create_business("T02覆盖")
    first = docx_bytes(["旧变量：{{旧变量}}"])
    second = docx_bytes(["新变量：{{新变量}}"])
    _ok(*api.upload("T02覆盖", "同名.docx", first))
    status, data = api.upload("T02覆盖", "同名.docx", second)
    _ok(status, data)
    assert data["file"] == "同名.docx"
    _, listing = api.get("/api/template/list?business=" + q("T02覆盖"))
    assert len(listing["templates"]) == 1
    assert {v["name"] for v in listing["templates"][0]["variables"]} == {"新变量"}


def test_template_filename_traversal(api, app_dir):
    api.create_business("T02文件名")
    status, data = api.upload("T02文件名", "../../逃逸.docx", docx_bytes(["{{甲}}"]))
    _ok(status, data)
    saved = data["file"]
    assert "/" not in saved and "\\" not in saved
    assert (app_dir / "templates" / "T02文件名" / saved).is_file()
    assert not (app_dir / "逃逸.docx").exists()


def test_template_delete(api, app_dir):
    api.create_business("T02删除")
    _ok(*api.upload("T02删除", "待删.docx", docx_bytes(["{{甲}}"])))
    status, data = api.post("/api/template/delete",
                            {"business": "T02删除", "file": "待删.docx"})
    _ok(status, data)
    assert data["ok"] is True
    assert not (app_dir / "templates" / "T02删除" / "待删.docx").exists()


def test_upload_empty_content_rejected(api):
    api.create_business("T02空文件")
    status, data = api.post("/api/template/upload", {
        "business": "T02空文件", "filename": "空.docx", "content_b64": "",
    })
    assert status == 400
    assert "模板内容为空" in data.get("error", "")


# ---------------------------------------------------------------- 变量 / 解析

def test_variables_state_shape(api):
    status, data = api.get("/api/variables/state?business=" + q("T01基础"))
    _ok(status, data)
    assert data["template_count"] == 1
    rows = {r["name"]: r for r in data["variables"]}
    assert set(rows) == set(DOCX_VARS)
    assert rows["姓名"]["required"] is True
    assert isinstance(rows["姓名"]["group"], str)
    assert "editable" in rows["姓名"]


def test_parse_single_with_fullwidth_colon(api):
    text = "姓名：张三\n身份证号: 360700199001011234\n手机：13800138000"
    status, data = api.post("/api/parse", {"text": text, "business": "T01基础"})
    _ok(status, data)
    assert data["multi"] is False
    fields = {f["field"]: f["value"] for f in data["fields"]}
    assert fields.get("姓名") == "张三"
    assert fields.get("身份证号") == "360700199001011234"


def test_parse_multi_two_people(api):
    text = (
        "张三\n身份证号：360700199001011234\n手机号：13800138000\n\n"
        "李四\n身份证号：360700199202022345\n手机号：13900139000"
    )
    status, data = api.post("/api/parse", {"text": text, "business": "T01基础", "multi": True})
    _ok(status, data)
    assert data["multi"] is True
    assert len(data["results"]) == 2

    text = "姓名：王五\n身份证号：360700199303033456"
    status, data = api.post("/api/parse", {"text": text, "business": "T01基础", "multi": True})
    _ok(status, data)
    assert len(data["results"]) == 1

    text = "姓名：赵六\n\n姓名：钱七"
    status, data = api.post("/api/parse", {"text": text, "business": "T01基础", "multi": True})
    _ok(status, data)
    assert len(data["results"]) == 2


def test_parse_empty_text(api):
    status, data = api.post("/api/parse", {"text": "   ", "business": "T01基础"})
    _ok(status, data)
    assert data["fields"] == []
    assert data["rule_errors"] == []


def test_evaluate_expression_whitelist(api):
    status, data = api.post("/api/evaluate", {"expression": "1+2*3", "variables": {}})
    _ok(status, data)
    assert data["ok"] and str(data["value"]) == "7"

    status, data = api.post("/api/evaluate", {"expression": "{{ 数量 * 2 }}", "variables": {"数量": "4"}})
    _ok(status, data)
    assert data["ok"] and str(data["value"]) == "8"

    status, data = api.post("/api/evaluate", {"expression": "__import__('os')", "variables": {}})
    _ok(status, data)
    assert data["ok"] is False


def test_filename_preview_slice(api):
    status, data = api.post("/api/filename", {
        "template": "{{姓名}}-{{身份证号[6:14]}}",
        "variables": {"姓名": "张三", "身份证号": "360700199001011234"},
        "business": "T01基础",
    })
    _ok(status, data)
    assert data["ok"] is True
    assert "张三-19900101" in data["filename"]


def test_preflight_empty_and_invalid(api):
    status, data = api.post("/api/preflight", {"business": "T01基础", "values": {}})
    _ok(status, data)
    assert data["empty_count"] >= 3

    status, data = api.post("/api/preflight", {
        "business": "T01基础",
        "values": {"姓名": "张三", "身份证号": "123", "激活日期": "20260101", "档案号": "A1"},
    })
    _ok(status, data)
    assert any(i["variable"] == "身份证号" for i in data["issues"])


# ---------------------------------------------------------------- 单人生成

def _gen_values(name="张三", date="20260103", archive="A-001"):
    return {"姓名": name, "身份证号": "360700199001011234",
            "激活日期": date, "档案号": archive}


def test_generate_single_docx(api, app_dir):
    status, data = api.generate_single("T01基础", _gen_values())
    _ok(status, data)
    assert data["success"] == 1 and data["fail"] == 0
    paths = [i["path"] for i in data["items"] if i["kind"] == "ok"]
    assert len(paths) == 1 and Path(paths[0]).is_file()

    text = read_docx_text(paths[0])
    assert "张三" in text
    assert "2026年1月3日" in text          # 日期格式化
    assert "A-001" in text                  # 表格内替换
    assert "{{" not in text

    assert data["ledger"], data.get("ledger_error")
    assert Path(data["ledger"]).is_file()
    assert "张三" in read_xlsx_text(data["ledger"])

    status, hist = api.get("/api/history?business=" + q("T01基础"))
    _ok(status, hist)
    assert len(hist["records"]) >= 1
    rec = hist["records"][0]
    status, restored = api.post("/api/history/restore",
                                {"business": "T01基础", "record_id": rec["id"]})
    _ok(status, restored)
    assert restored["values"].get("姓名") == "张三"


def test_generate_single_xlsx(api):
    status, data = api.generate_single(
        "T02表格", {"姓名": "李四", "金额": "1,234.50"}, name_template="{{姓名}}_明细")
    _ok(status, data)
    assert data["success"] == 1
    path = [i["path"] for i in data["items"] if i["kind"] == "ok"][0]
    text = read_xlsx_text(path)
    assert "李四" in text and "1,234.50" in text


def test_special_characters_preserved(api):
    weird = '张<三>&"四"'
    status, data = api.generate_single("T01基础", _gen_values(name=weird))
    _ok(status, data)
    assert data["success"] == 1
    path = [i["path"] for i in data["items"] if i["kind"] == "ok"][0]
    assert weird in read_docx_text(path)


def test_name_template_and_append_sequence(api):
    values = _gen_values(name="重名测试")
    first = _ok(*api.generate_single("T01基础", values, name_template="{{姓名}}_回执"))
    second = _ok(*api.generate_single("T01基础", values, name_template="{{姓名}}_回执"))
    p1 = [i["path"] for i in first["items"] if i["kind"] == "ok"][0]
    p2 = [i["path"] for i in second["items"] if i["kind"] == "ok"][0]
    assert Path(p1).name.startswith("重名测试_回执")
    assert p1 != p2
    assert Path(p1).is_file() and Path(p2).is_file()


def test_output_mode_folder(api, app_dir):
    status, data = api.generate_single("T01基础", _gen_values(name="文件夹甲"), output_mode="folder")
    _ok(status, data)
    path = Path([i["path"] for i in data["items"] if i["kind"] == "ok"][0])
    output_root = app_dir / "generated"
    assert path.parent != output_root
    assert path.parent.is_dir()


def test_auto_number_increments(api):
    api.create_business("T03编号")
    _ok(*api.upload("T03编号", "编号.docx", docx_bytes(["姓名：{{姓名}}", "档案号：{{档案号}}"])))
    _ok(*api.post("/api/settings", {"settings": {"auto_number_fields": {"档案号": "XJH20260001"}}}))

    texts = []
    for name in ("甲", "乙"):
        status, data = api.generate_single("T03编号", {"姓名": name})
        _ok(status, data)
        assert data["success"] == 1
        path = [i["path"] for i in data["items"] if i["kind"] == "ok"][0]
        texts.append(read_docx_text(path))
    assert "XJH20260001" in texts[0]
    assert "XJH20260002" in texts[1]

    status, state = api.get("/api/number/state?business=" + q("T03编号"))
    _ok(status, state)
    field = state["fields"][0]
    assert field["next"] == "XJH20260003"
    _ok(*api.post("/api/settings", {"settings": {"auto_number_fields": {}}}))


def test_name_template_cannot_escape_output(api, app_dir):
    api.create_business("T01越界")
    _ok(*api.upload("T01越界", "越界.docx", docx_bytes(["姓名：{{姓名}}"])))
    status, data = api.generate_single(
        "T01越界", {"姓名": "越界"},
        name_template="../../逃逸_{{姓名}}",
    )
    _ok(status, data)
    assert data["success"] == 1
    path = Path([i["path"] for i in data["items"] if i["kind"] == "ok"][0])
    assert path.is_relative_to(app_dir / "generated")
    assert ".." not in path.name
    assert not (app_dir.parent / f"逃逸_越界.docx").exists()


def test_template_without_variables(api):
    api.create_business("T07无变量")
    _ok(*api.upload("T07无变量", "固定.docx", docx_bytes(["这是一份固定文本，没有占位符。"])))
    status, data = api.generate_single("T07无变量", {})
    _ok(status, data)
    assert data["success"] == 1
    path = [i["path"] for i in data["items"] if i["kind"] == "ok"][0]
    assert "固定文本" in read_docx_text(path)


def test_roster_add_rows_rejects_empty(api):
    status, data = api.post("/api/roster/add-rows", {"business": BATCH, "rows": []})
    assert status == 400
    assert "没有可加入的数据" in data.get("error", "")


def test_config_restore_rejects_bad_zip(api):
    status, data = api.post("/api/config/restore", {
        "filename": "坏包.zip",
        "content_b64": base64.b64encode(b"not a zip").decode("ascii"),
    })
    assert status == 400
    assert "error" in data


# ---------------------------------------------------------------- 名单批次

BATCH = "T04批量"


def _batch_docx(api):
    api.create_business(BATCH)
    _ok(*api.upload(BATCH, "批量.docx", docx_bytes(["姓名：{{姓名}}", "手机号：{{手机号}}"])))


def test_roster_add_and_merge(api):
    _batch_docx(api)
    rows = [{"姓名": "甲", "手机号": "13800000001"},
            {"姓名": "乙", "手机号": "13800000002"}]
    status, data = api.post("/api/roster/add-rows", {"business": BATCH, "rows": rows})
    _ok(status, data)
    assert data["added"] == 2
    assert "姓名" in data["columns"]

    status, data = api.post("/api/roster/add-rows", {
        "business": BATCH,
        "rows": [{"姓名": "甲", "手机号": "13900000009"}],
    })
    _ok(status, data)
    assert data["conflicts"] >= 1
    by_name = {r["姓名"]: r for r in data["rows"]}
    assert by_name["甲"]["手机号"] == "13800000001"   # 不覆盖已有值


def test_roster_import_csv_with_bom(api):
    content = csv_bytes(["姓名", "手机号"], [["丙", "13700000001"], ["丁", "13700000002"]], with_bom=True)
    status, data = api.post("/api/roster/import", {
        "business": BATCH, "filename": "名单.csv",
        "content_b64": base64.b64encode(content).decode("ascii"),
    })
    _ok(status, data)
    assert data["added"] == 2
    names = {r["姓名"] for r in data["rows"]}
    assert {"丙", "丁"} <= names


def test_roster_bulk_set(api):
    status, data = api.post("/api/roster/bulk-set", {
        "business": BATCH, "column": "手机号", "value": "13911112222",
        "scope": "all",
    })
    _ok(status, data)
    assert data["affected"] >= 4
    assert all(r["手机号"] == "13911112222" for r in data["rows"])


def test_roster_export_and_download(api, app_dir):
    status, data = api.post("/api/roster/export", {"business": BATCH, "format": "xlsx"})
    _ok(status, data)
    path = Path(data["path"])
    assert path.is_file()
    assert "姓名" in read_xlsx_text(path)

    status, raw, _ = api.download(path)
    assert status == 200 and raw[:2] == b"PK"


def test_roster_duplicate_delete_and_restore(api):
    _, before = api.get("/api/roster/state?business=" + q(BATCH))
    n = len(before["rows"])

    status, data = api.post("/api/roster/duplicate-row", {"business": BATCH, "index": 0})
    _ok(status, data)
    assert len(data["rows"]) == n + 1

    status, data = api.post("/api/roster/delete-rows", {"business": BATCH, "indices": [0]})
    _ok(status, data)
    assert len(data["rows"]) == n

    _, trash = api.get("/api/roster/trash?business=" + q(BATCH))
    assert len(trash["trash"]) >= 1

    status, data = api.post("/api/roster/restore-trash", {"business": BATCH, "index": 0})
    _ok(status, data)
    assert len(data["rows"]) == n + 1


def test_batch_generate_selected_and_pending(api):
    _batch_docx(api)
    status, data = api.post("/api/roster/add-rows", {
        "business": BATCH,
        "rows": [{"姓名": "戊", "手机号": "13600000001"},
                 {"姓名": "己", "手机号": "13600000002"}],
    })
    _ok(status, data)

    _, state = api.get("/api/roster/state?business=" + q(BATCH))
    total = len(state["rows"])

    status, data = api.post("/api/generate/batch", {
        "business": BATCH, "scope": "selected", "indices": [0],
    })
    _ok(status, data)
    assert data["success"] == 1
    assert data["rows"][0]["status"] == "generated"

    status, data = api.post("/api/generate/batch", {"business": BATCH, "scope": "pending"})
    _ok(status, data)
    assert data["success"] == total - 1
    assert all(r["status"] == "generated" for r in data["rows"])


# ---------------------------------------------------------------- 设置 / 规则 / 备份

def test_settings_roundtrip(api):
    status, data = api.get("/api/settings")
    _ok(status, data)
    assert "rename_strategy" in data["settings"]

    updates = {
        "theme": "dark", "rename_strategy": "overwrite",
        "print_copies": 3, "printer_name": "测试机",
        "open_generated_files": True, "auto_print_after_open": True,
    }
    status, data = api.post("/api/settings", {"settings": updates})
    _ok(status, data)
    _, data = api.get("/api/settings")
    saved = data["settings"]
    for key, value in updates.items():
        assert saved[key] == value

    _ok(*api.post("/api/settings", {"settings": {"theme": "ink", "rename_strategy": "append_seq",
                                                 "open_generated_files": False,
                                                 "auto_print_after_open": False}}))


def test_rules_aliases_roundtrip(api):
    _, data = api.get("/api/rules?kind=aliases")
    original = data["aliases"]
    try:
        status, data = api.post("/api/rules", {
            "kind": "aliases", "data": {"测试标准": ["测试别名"]},
        })
        _ok(status, data)
        assert data["ok"] is True
        _, data = api.get("/api/rules?kind=aliases")
        assert data["aliases"]["测试标准"] == ["测试别名"]
    finally:
        api.post("/api/rules", {"kind": "aliases", "data": original})


def test_recognition_rules_roundtrip(api):
    payload = [{"label": "测试字段", "keywords": ["测试关键词"], "type": "text"}]
    status, data = api.post("/api/rules", {"kind": "recognition", "data": payload})
    _ok(status, data)
    assert data["ok"] is True
    _, data = api.get("/api/rules?kind=recognition")
    assert isinstance(data["recognition"], list)


def test_config_backup_and_restore(api, app_dir):
    status, data = api.post("/api/config/backup", {"include_history": False})
    _ok(status, data)
    path = Path(data["path"])
    assert path.is_file() and path.suffix == ".zip"
    assert Path(path).is_relative_to(app_dir)

    status, raw, _ = api.download(path)
    assert status == 200 and raw[:2] == b"PK"

    # 备份后改设置，再用备份恢复：进程内配置也应回到备份时的值
    _ok(*api.post("/api/settings", {"settings": {"theme": "sepia"}}))
    status, data = api.post("/api/config/restore", {
        "filename": "backup.zip",
        "content_b64": base64.b64encode(raw).decode("ascii"),
    })
    _ok(status, data)
    assert data["ok"] is True
    _, current = api.get("/api/settings")
    assert current["settings"]["theme"] == "ink"


def test_history_clear(api):
    _, hist = api.get("/api/history?business=" + q("T01基础"))
    if not hist["records"]:
        api.generate_single("T01基础", _gen_values(name="清历史前"))
    status, data = api.post("/api/history/clear", {"business": "T01基础"})
    _ok(status, data)
    assert data["cleared"] >= 1
    _, data = api.get("/api/history?business=" + q("T01基础"))
    assert data["records"] == []


def test_rename_variables_in_template(api, app_dir):
    api.create_business("T08改名")
    _ok(*api.upload("T08改名", "旧模板.docx", docx_bytes(["客户：{{旧名}}"])))
    status, data = api.post("/api/template/rename-vars", {
        "business": "T08改名", "name_map": {"旧名": "客户名"},
    })
    _ok(status, data)
    assert data["changed"] == 1
    assert Path(data["backup"]).is_dir()

    _, listing = api.get("/api/template/list?business=" + q("T08改名"))
    assert {v["name"] for v in listing["templates"][0]["variables"]} == {"客户名"}


def test_last_data_save_and_apply(api):
    values = {"姓名": "上次的人", "激活日期": "20260202"}
    status, data = api.post("/api/variables/save-last", {"business": "T01基础", "values": values})
    _ok(status, data)
    assert data["ok"] is True

    status, data = api.post("/api/variables/apply-last", {"business": "T01基础"})
    _ok(status, data)
    assert data["values"].get("姓名") == "上次的人"


def test_number_set_next_and_rollback(api):
    _ok(*api.post("/api/settings", {"settings": {"auto_number_fields": {"档案号": "XJH20260001"}}}))
    try:
        status, data = api.post("/api/number/set-next", {
            "business": "T03编号", "field": "档案号", "value": "XJH20260050",
        })
        _ok(status, data)
        assert data["next"] == "XJH20260050"

        status, state = api.get("/api/number/state?business=" + q("T03编号"))
        _ok(status, state)
        assert state["fields"][0]["next"] == "XJH20260050"

        status, data = api.post("/api/number/rollback", {"business": "T03编号", "field": "档案号"})
        _ok(status, data)
        assert data["next"] != "XJH20260050"
    finally:
        _ok(*api.post("/api/settings", {"settings": {"auto_number_fields": {}}}))


def test_batch_create_rename_activate_delete(api):
    status, data = api.post("/api/roster/batch/create", {"business": BATCH, "name": "第二批次"})
    _ok(status, data)
    batch_id = data["batch_id"]
    assert batch_id

    status, data = api.post("/api/roster/batch/rename", {
        "business": BATCH, "batch_id": batch_id, "name": "改名批次",
    })
    _ok(status, data)

    status, data = api.post("/api/roster/batch/activate", {"business": BATCH, "batch_id": batch_id})
    _ok(status, data)
    _, state = api.get("/api/roster/state?business=" + q(BATCH))
    names = {b["name"] for b in state["batches"]}
    assert "改名批次" in names
    assert state["active_batch"] and state["active_batch"]["id"] == batch_id

    status, data = api.post("/api/roster/batch/delete", {"business": BATCH, "batch_id": batch_id})
    _ok(status, data)
    assert data["ok"] is True
    _, state = api.get("/api/roster/state?business=" + q(BATCH))
    assert "改名批次" not in {b["name"] for b in state["batches"]}


def test_print_existing_file_degrades(api, app_dir):
    target = app_dir / "generated" / "打印探针.docx"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(docx_bytes(["打印探针"]))
    status, data = api.post("/api/print", {"files": [str(target)], "copies": 1})
    _ok(status, data)
    assert data["printed"] + data["failed"] == 1


# ---------------------------------------------------------------- 下载 / 打开 / 打印 / 老格式

def test_download_blocks_outside_paths(api, app_dir):
    assert api.download("/etc/passwd")[0] == 403
    # 隔离目录内、但不在 generated/.docfill_state/config 下的文件同样拒绝
    (app_dir / "server.log").write_text("log", encoding="utf-8")
    assert api.download(app_dir / "server.log")[0] == 403
    assert api.download(app_dir / "generated" / "不存在.docx")[0] == 404


def test_download_generated_file(api, app_dir):
    target = app_dir / "generated" / "下载探针.docx"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"PK\x03\x04probe")
    status, raw, headers = api.download(target)
    assert status == 200
    assert raw == b"PK\x03\x04probe"
    assert "attachment" in headers.get("Content-Disposition", "")


def test_open_files_and_print_degrade(api):
    status, data = api.post("/api/open-files", {"files": ["/no/such/file.docx"]})
    _ok(status, data)
    assert data["ok"] is False and data["opened"] == 0

    status, data = api.post("/api/print", {"files": ["/no/such/file.docx"], "copies": 1})
    _ok(status, data)
    assert data["printed"] == 0
    assert data["failed"] >= 1 or data.get("error")


def test_legacy_backends_and_fake_convert(api, app_dir):
    """老格式转换：没有 WPS/Office 时必须明确失败；有的机器 WPS 容错强，
    会把假 .doc 当纯文本强行转出——这时产物必须是合法的 OOXML 包，
    绝不能是空文件或坏文件却报成功。"""
    import zipfile

    status, data = api.get("/api/legacy/backends")
    _ok(status, data)
    assert isinstance(data["backends"], dict)

    status, data = api.post("/api/legacy/convert", {
        "business": "T09转换", "files": [{
            "filename": "假文档.doc",
            "content_b64": base64.b64encode(b"not a real doc").decode("ascii"),
        }],
    })
    _ok(status, data)
    assert data["outcomes"]
    out = data["outcomes"][0]
    has_word = bool((api.get("/api/legacy/backends")[1].get("backends") or {}).get("word"))
    if out["ok"]:
        assert has_word, "没有 Word/WPS 后端却报告转换成功"
        target = app_dir / "templates" / "_已转换" / "T09转换" / out["target"]
        assert target.is_file() and target.stat().st_size > 0
        assert zipfile.is_zipfile(target), "转换产物不是合法的 OOXML 包"
    else:
        assert out["message"], "失败时必须给出原因"


# ---------------------------------------------------------------- 并发 / 批量规模

def test_concurrent_generation_unique_numbers(api):
    api.create_business("T05并发")
    _ok(*api.upload("T05并发", "并发.docx", docx_bytes(["姓名：{{姓名}}", "档案号：{{档案号}}"])))
    _ok(*api.post("/api/settings", {"settings": {"auto_number_fields": {"档案号": "BH20260001"}}}))

    import concurrent.futures

    def one(i):
        return api.generate_single("T05并发", {"姓名": f"并发{i}"})

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(one, range(4)))
        for status, data in results:
            _ok(status, data)
            assert data["success"] == 1

        numbers = set()
        import re
        for _, data in results:
            path = [i["path"] for i in data["items"] if i["kind"] == "ok"][0]
            text = read_docx_text(path)
            numbers.update(re.findall(r"BH2026\d+", text))
        assert len(numbers) == 4, f"编号重复：{sorted(numbers)}"
    finally:
        _ok(*api.post("/api/settings", {"settings": {"auto_number_fields": {}}}))


def test_batch_generate_eight_rows(api):
    api.create_business("T06规模")
    _ok(*api.upload("T06规模", "规模.docx", docx_bytes(["姓名：{{姓名}}"])))
    rows = [{"姓名": f"规模{i:02d}"} for i in range(8)]
    _ok(*api.post("/api/roster/add-rows", {"business": "T06规模", "rows": rows}))

    status, data = api.post("/api/generate/batch", {"business": "T06规模", "scope": "pending"})
    _ok(status, data)
    assert data["success"] == 8 and data["fail"] == 0
    assert all(r["status"] == "generated" for r in data["rows"])


# ---------------------------------------------------------------- 模板全局索引 / 最近使用

def test_template_index_search_data_and_recent(api):
    a, b = "T11索引甲", "T11索引乙"
    api.create_business(a); api.create_business(b)
    _ok(*api.upload(a, "甲表.docx", docx_bytes(["姓名：{{姓名}}", "激活日期：{{激活日期}}"])))
    _ok(*api.upload(b, "乙表.docx", docx_bytes(["姓名：{{姓名}}", "单位：{{单位}}"])))

    status, data = api.get("/api/template/index")
    _ok(status, data)
    names = [x["name"] for x in data["businesses"]]
    assert a in names and b in names
    entries = [t for t in data["templates"] if t["business"] in (a, b)]
    assert {(t["business"], t["file"]) for t in entries} == {(a, "甲表.docx"), (b, "乙表.docx")}
    ja = next(t for t in entries if t["business"] == a)
    assert set(ja["variables"]) == {"姓名", "激活日期"}
    assert ja["error"] in ("", None)
    assert isinstance(ja["mtime"], float) and ja["mtime"] > 0

    # 生成成功后，该模板排到「最近使用」第一位
    status, gen = api.generate_single(a, {"姓名": "索引张三", "激活日期": "20260201"})
    _ok(status, gen)
    assert gen["success"] == 1
    status, data2 = api.get("/api/template/index")
    _ok(status, data2)
    assert data2["recent"], "生成后应有最近使用记录"
    assert data2["recent"][0]["business"] == a and data2["recent"][0]["file"] == "甲表.docx"

    # 删除业务后，索引与最近使用里都不再出现
    _ok(*api.post("/api/business/delete", {"name": a}))
    _ok(*api.post("/api/business/delete", {"name": b}))
    status, data3 = api.get("/api/template/index")
    _ok(status, data3)
    assert not any(t["business"] in (a, b) for t in data3["templates"])
    assert not any(r["business"] == a and r["file"] == "甲表.docx" for r in data3["recent"])
