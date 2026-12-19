# -*- coding: utf-8 -*-
"""移动端交互验收（Playwright + Edge，390x844）：
登录流程、WOL 确认 Sheet、MSI/<phone> 详情与危险操作闸门、监控切换、UI 提交任务→Pi 执行完成。"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18820"
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else r"<home>\.zcode\workspace\draft-75021169-ca2d-4d3e-9fd8-d6db2366acb2\shots")
OUT.mkdir(parents=True, exist_ok=True)
TOKEN = Path(r"<home>\bin\zongkongtai\data\admin.token").read_text(encoding="utf-8").strip()

R = {"pass": [], "fail": [], "console_errors": [], "page_errors": []}


def check(name, cond, detail=""):
    (R["pass"] if cond else R["fail"]).append({"name": name, "detail": detail})


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    page.on("console", lambda m: R["console_errors"].append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: R["page_errors"].append(str(e)))
    page.goto(BASE + "/", wait_until="networkidle")
    page.wait_for_selector("#login:not(.hidden)")
    page.fill("#tokenInput", "wrong-token-xxx")
    page.click("#loginBtn")
    page.wait_for_function("document.getElementById('loginErr').textContent.length > 0", timeout=8000)
    check("错误 token 被拒绝并显示提示", "无效" in page.inner_text("#loginErr") or "失败" in page.inner_text("#loginErr"), page.inner_text("#loginErr"))
    page.fill("#tokenInput", TOKEN)
    page.click("#loginBtn")
    page.wait_for_selector("#app:not(.hidden) #deviceGrid .device-card", timeout=15000)
    check("正确 token 登录成功", page.locator("#deviceGrid .device-card").count() == 7, "cards=%d" % page.locator("#deviceGrid .device-card").count())

    # 快捷动作：WOL sheet
    wolbtn = page.locator('#quickActions [data-quick="wol"]')
    if wolbtn.is_enabled():
        wolbtn.click()
        page.wait_for_selector("#sheet:not(.hidden)")
        body = page.inner_text("#sheetBody")
        check("WOL 确认 Sheet 显示策略说明", "目标设备" in body and "禁开机窗口" in body, body[:80].replace("\n", " "))
        page.click("#sheetCancel")
        page.wait_for_selector("#sheet.hidden", state="attached")
        check("Sheet 取消关闭", page.locator("#sheet").get_attribute("class").find("hidden") >= 0)
    else:
        check("WOL 在禁开窗口被禁用", True, "button disabled: " + (wolbtn.get_attribute("title") or ""))

    # MSI 详情
    page.click('#deviceGrid .device-card[data-device="msi"]')
    page.wait_for_selector("#view-device .tile-grid")
    time.sleep(0.4)
    page.screenshot(path=str(OUT / "07-device-msi.png"), full_page=True)
    msi_text = page.inner_text("#view-device")
    check("MSI 详情含 WOL 开机与关机按钮", "WOL 开机" in msi_text and "关机 MSI" in msi_text)
    danger = page.locator('#view-device .action-btn.danger')
    check("MSI 关机为危险样式(长按)", danger.count() >= 1)
    # 点开关机 sheet 看长按文案，然后取消
    danger.first.click()
    page.wait_for_selector("#sheet:not(.hidden)")
    sb = page.inner_text("#sheetBody")
    check("危险操作 Sheet 要求长按确认", "长按" in sb and "danger" in page.get_attribute("#sheetConfirm", "class"))
    page.screenshot(path=str(OUT / "08-sheet-danger.png"))
    page.click("#sheetCancel")

    # <phone> 详情：无 reboot 按钮
    page.click('.tab[data-tab="devices"]')
    page.wait_for_selector('#deviceList .device-row[data-device="phone"]')
    page.click('#deviceList .device-row[data-device="phone"]')
    page.wait_for_selector("#view-device .tile-grid")
    time.sleep(0.4)
    page.screenshot(path=str(OUT / "09-device-phone.png"), full_page=True)
    phone_text = page.inner_text("#view-device")
    btns = [b.inner_text() for b in page.locator("#view-device .action-btn").all()]
    check("<phone> 页面标注禁止重启禁令", "严禁 reboot/poweroff/fastboot" in phone_text, phone_text[:120].replace("\n", " "))
    check("<phone> 无任何重启/关机按钮", not any(("重启" in b or "关机" in b or "reboot" in b.lower()) for b in btns), str(btns))
    # <phone> 刷新心跳（只读动作）
    if page.locator('#view-device [data-action="phone.refresh"]').count():
        page.click('#view-device [data-action="phone.refresh"]')
        page.wait_for_function("document.getElementById('toast').textContent.length > 0", timeout=10000)
        t = page.inner_text("#toast")
        check("<phone> 刷新云端心跳动作返回", "<phone>" in t, t)

    # 监控：切温度指标
    page.click('.tab[data-tab="monitor"]')
    page.wait_for_selector("#chart canvas", timeout=15000)
    page.click('#monMetricChips [data-mon-metric="cpu"]')
    page.click('#monMetricChips [data-mon-metric="mem_pct"]')
    page.click('#monMetricChips [data-mon-metric="temp"]')
    time.sleep(1.0)
    legend = page.inner_text("#chartLegend")
    check("监控可切换为温度单指标曲线", "温度" in legend and "CPU" not in legend, legend.replace("\n", " "))
    page.screenshot(path=str(OUT / "10-monitor-temp.png"))

    # 任务：UI 提交 → Pi 执行
    page.click('.tab[data-tab="tasks"]')
    page.wait_for_selector("#taskForm")
    marker = "ui-e2e-" + str(int(time.time()))
    page.fill("#taskTitle", "UI 端到端验收任务")
    page.select_option("#taskTarget", "pi")
    page.fill("#taskScript", "echo %s; hostname" % marker)
    page.fill("#taskTimeout", "30")
    page.click('#taskForm button[type="submit"]')
    page.wait_for_function("document.getElementById('taskMsg').textContent.indexOf('已提交') >= 0", timeout=10000)
    check("UI 提交任务成功", True, page.inner_text("#taskMsg"))
    ok = False
    for _ in range(25):
        time.sleep(2)
        txt = page.inner_text("#taskList")
        if marker in txt and "已完成" in txt:
            ok = True
            break
    check("UI 提交的 Pi 任务执行完成并回传输出", ok)
    page.screenshot(path=str(OUT / "11-tasks-after.png"), full_page=True)
    browser.close()

R["summary"] = {"pass": len(R["pass"]), "fail": len(R["fail"]), "console_errors": len(R["console_errors"]), "page_errors": len(R["page_errors"])}
print(json.dumps(R, ensure_ascii=False, indent=1))
(OUT / "ui_interact_report.json").write_text(json.dumps(R, ensure_ascii=False, indent=1), encoding="utf-8")
