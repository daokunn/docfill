"""DocFill 网页版浏览器冒烟测试（Playwright）。

覆盖：新建业务 → 上传模板 → 填变量 → 生成 → 结果面板，
设置保存与主题、批量粘贴导入，并收集页面 JS 异常。
"""

import pytest

_pw_api = pytest.importorskip("playwright.sync_api")
sync_playwright = _pw_api.sync_playwright

from tests.webapp_helpers import docx_bytes  # noqa: E402


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        try:
            instance = p.chromium.launch()
        except Exception as exc:  # 没装浏览器内核时跳过，不算失败
            pytest.skip(f"Chromium 不可用：{exc}")
        yield instance
        instance.close()


@pytest.fixture()
def page(browser, api):
    ctx = browser.new_context(viewport={"width": 1360, "height": 900})
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(api.base + "/", wait_until="networkidle")
    pg.wait_for_timeout(500)
    yield pg, errors
    ctx.close()


def test_single_flow_and_result_actions(page, api, tmp_path):
    pg, errors = page
    biz = "UI单人测试"

    # 新建业务（自定义输入框，不是原生 prompt）
    pg.click("#btnNewBiz")
    pg.wait_for_selector("#promptModal:not([hidden])")
    pg.fill("#promptInput", biz)
    pg.click("#btnPromptOk")
    pg.wait_for_function(
        "name => document.getElementById('bizSelect').value === name", arg=biz, timeout=8000)
    assert pg.input_value("#bizSelect") == biz

    # 上传模板
    tpl = tmp_path / "回执.docx"
    tpl.write_bytes(docx_bytes(["姓名：{{姓名}}", "激活日期：{{激活日期}}"]))
    pg.set_input_files("#tplInput", str(tpl))
    pg.wait_for_function(
        "() => document.querySelectorAll('#varBody input').length >= 2", timeout=10000)
    pg.wait_for_timeout(400)  # 等上传后的二次渲染稳定，避免元素被替换

    inputs = pg.locator("#varBody input")
    assert inputs.count() >= 2
    inputs.nth(0).fill("界面张三")
    inputs.nth(1).fill("20260105")

    # 生成
    pg.click("#btnGenerateSingle")
    pg.wait_for_selector("#resultPanel:not([hidden])", timeout=20000)
    title = pg.text_content("#resultTitle")
    assert "成功 1" in title and "失败 0" in title

    actions = pg.eval_on_selector_all(
        "#resultBody .result-actions button", "els => els.map(e => e.textContent)")
    assert any("打开输出目录" in a for a in actions)
    assert any("打印" in a for a in actions)
    assert any("打开生成的文件" in a for a in actions)

    # 生成设置里能改份数并保存；主题切换立即生效并可持久
    pg.click("#btnSettings")
    pg.wait_for_selector("#settingsModal:not([hidden])")
    pg.fill("#setPrintCopies", "2")
    pg.select_option("#setTheme", "dark")
    pg.click("#btnSaveSettings")
    pg.wait_for_timeout(600)
    assert pg.get_attribute("html", "data-theme") == "dark"

    pg.reload(wait_until="networkidle")
    pg.wait_for_timeout(500)
    assert pg.get_attribute("html", "data-theme") == "dark"

    assert errors == [], errors


def test_batch_paste_import(page, api):
    pg, errors = page
    biz = "UI批量测试"
    pg.click("#btnNewBiz")
    pg.wait_for_selector("#promptModal:not([hidden])")
    pg.fill("#promptInput", biz)
    pg.click("#btnPromptOk")
    pg.wait_for_function(
        "name => document.getElementById('bizSelect').value === name", arg=biz, timeout=8000)

    content = docx_bytes(["姓名：{{姓名}}", "手机号：{{手机号}}"])
    import base64
    status, data = api.upload(biz, "批量.docx", content)
    assert status == 200, data

    pg.click('.mode-tab[data-mode="batch"]')
    pg.wait_for_timeout(400)
    pg.click("#btnPasteRoster")
    pg.wait_for_selector("#pasteRosterModal:not([hidden])")
    pg.fill("#rosterPasteText",
            "张三\n手机号：13800000001\n\n李四\n手机号：13800000002")
    pg.click("#btnRosterPasteImport")
    pg.wait_for_selector("#pasteRosterModal", state="hidden", timeout=15000)
    pg.wait_for_function(
        "() => document.querySelectorAll('#rosterBody tr').length >= 2", timeout=10000)

    names = pg.evaluate("() => state.roster.rows.map(r => r['姓名'] || '')")
    assert "张三" in names and "李四" in names

    assert errors == [], errors


def test_paste_without_name_warns_instead_of_silent_merge(page, api):
    pg, errors = page
    biz = "UI缺姓名"
    pg.click("#btnNewBiz")
    pg.wait_for_selector("#promptModal:not([hidden])")
    pg.fill("#promptInput", biz)
    pg.click("#btnPromptOk")
    pg.wait_for_function(
        "name => document.getElementById('bizSelect').value === name", arg=biz, timeout=8000)

    status, data = api.upload(biz, "批量.docx", docx_bytes(["姓名：{{姓名}}", "手机号：{{手机号}}"]))
    assert status == 200, data

    pg.click('.mode-tab[data-mode="batch"]')
    pg.wait_for_timeout(400)
    pg.click("#btnPasteRoster")
    pg.wait_for_selector("#pasteRosterModal:not([hidden])")
    pg.fill("#rosterPasteText", "甲\n手机号：13800000003")
    pg.click("#btnRosterPasteParse")
    pg.wait_for_timeout(1200)
    hint = pg.text_content("#rosterPasteHint")
    assert "缺少" in hint and "姓名" in hint

    pg.click("#btnRosterPasteImport")
    pg.wait_for_selector("#pasteRosterModal", state="hidden", timeout=15000)
    assert pg.evaluate("() => state.roster.rows.length") == 0
    assert errors == [], errors
