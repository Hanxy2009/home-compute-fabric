# -*- coding: utf-8 -*-
"""移动端 UI 冒烟：Playwright + 本机 Edge，390x844 视口，逐 Tab 截图并检查溢出/console 错误。"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:18820"
TOKEN = Path(r"<home>\bin\zongkongtai\data\admin.token").read_text(encoding="utf-8").strip()
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else r"<home>\.zcode\workspace\draft-75021169-ca2d-4d3e-9fd8-d6db2366acb2\shots")
OUT.mkdir(parents=True, exist_ok=True)


def main():
    report = {"console_errors": [], "page_errors": [], "checks": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        page.on("console", lambda m: report["console_errors"].append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: report["page_errors"].append(str(e)))
        page.goto(BASE + "/?token=" + TOKEN, wait_until="networkidle", timeout=30000)
        page.wait_for_selector("#deviceGrid .device-card", timeout=15000)
        time.sleep(1.0)
        page.screenshot(path=str(OUT / "01-home.png"), full_page=False)

        def overflow():
            return page.evaluate("() => ({sw: document.documentElement.scrollWidth, iw: window.innerWidth, bw: document.body.scrollWidth})")

        report["checks"].append({"view": "home", "overflow": overflow()})

        # 设备 tab
        page.click('.tab[data-tab="devices"]')
        page.wait_for_selector("#deviceList .device-row")
        time.sleep(0.4)
        page.screenshot(path=str(OUT / "02-devices.png"))
        report["checks"].append({"view": "devices", "overflow": overflow()})

        # 详情：WU
        page.click('#deviceList .device-row[data-device="wu"]')
        page.wait_for_selector("#view-device .tile-grid")
        time.sleep(0.4)
        page.screenshot(path=str(OUT / "03-device-wu.png"), full_page=True)
        report["checks"].append({"view": "device-wu", "overflow": overflow()})

        # 监控
        page.click('.tab[data-tab="monitor"]')
        page.wait_for_selector("#chart canvas", timeout=15000)
        time.sleep(1.0)
        page.screenshot(path=str(OUT / "04-monitor.png"))
        report["checks"].append({"view": "monitor", "overflow": overflow()})
        # 切到 24h
        page.click('#monWindowChips [data-mon-window="24h"]')
        time.sleep(0.8)
        page.click('#monMetricChips [data-mon-metric="temp"]')
        time.sleep(0.8)
        page.screenshot(path=str(OUT / "05-monitor-24h.png"))
        report["checks"].append({"view": "monitor-24h", "overflow": overflow()})

        # 任务
        page.click('.tab[data-tab="tasks"]')
        page.wait_for_selector("#taskForm")
        time.sleep(0.8)
        page.screenshot(path=str(OUT / "06-tasks.png"), full_page=True)
        report["checks"].append({"view": "tasks", "overflow": overflow()})

        # 登录页（新 context）
        ctx2 = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True)
        p2 = ctx2.new_page()
        p2.goto(BASE + "/", wait_until="networkidle")
        p2.wait_for_selector("#login:not(.hidden)")
        time.sleep(0.4)
        p2.screenshot(path=str(OUT / "00-login.png"))
        report["checks"].append({"view": "login", "overflow": p2.evaluate("() => ({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")})
        ctx2.close()
        browser.close()
    print(json.dumps(report, ensure_ascii=False, indent=1))
    Path(OUT / "ui_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
