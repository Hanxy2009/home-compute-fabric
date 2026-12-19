# -*- coding: utf-8 -*-
"""打磨 v2 验收：Android 返回手势（popstate 历史栈）+ WU PerfHub 功率滑块/预设/时长/应用/清除 + 截图。"""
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


def plan_cap_now():
    import datetime
    try:
        pol = json.loads(Path(r"<home>\bin\power_policy.json").read_text(encoding="utf-8"))
        cn = pol.get("cpu_night") or {}

        def hm(x):
            h, m = str(x).split(":")
            return int(h), int(m)

        w1, w2 = hm(cn.get("window_start", "23:00")), hm(cn.get("window_end", "06:40"))
        now = datetime.datetime.now()
        cur = (now.hour, now.minute)
        inw = (w1 <= cur < w2) if w1 <= w2 else (cur >= w1 or cur < w2)
        if not inw:
            return 100
        for ph in (cn.get("phases") or []):
            ps, pe = hm(ph.get("start")), hm(ph.get("end"))
            if (ps <= cur < pe) if ps <= pe else (cur >= ps or cur < pe):
                return int(ph.get("cap", 100))
    except Exception:
        pass
    return 100


def check(name, cond, detail=""):
    (R["pass"] if cond else R["fail"]).append({"name": name, "detail": str(detail)[:200]})


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
    pg = ctx.new_page()
    pg.on("console", lambda m: R["console_errors"].append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: R["page_errors"].append(str(e)))
    pg.goto(BASE + "/?token=" + TOKEN, wait_until="networkidle", timeout=30000)
    pg.wait_for_selector("#deviceGrid .device-card", timeout=15000)
    time.sleep(0.6)

    def visible(view_id):
        return pg.locator("#" + view_id).evaluate("e => e.classList.contains('active')")

    # 1) 首页卡片 -> 设备详情 -> 系统返回 -> 回首页
    pg.click('#deviceGrid .device-card[data-device="wu"]')
    pg.wait_for_selector("#view-device .tile-grid")
    check("openDevice 显示详情并写入 #device", visible("view-device") and "#device" in pg.url, pg.url)
    pg.go_back()
    time.sleep(0.4)
    check("返回手势：详情 → 上一级（首页）", visible("view-home") and not visible("view-device"), pg.url)
    check("返回后 hash 清理", "#device" not in pg.url, pg.url)

    # 2) 设备 Tab -> 详情 -> 返回按钮 -> 回设备 Tab
    pg.click('.tab[data-tab="devices"]')
    pg.wait_for_selector("#deviceList .device-row")
    pg.click('#deviceList .device-row[data-device="msi"]')
    pg.wait_for_selector("#view-device .tile-grid")
    check("从设备 Tab 打开详情", visible("view-device"))
    pg.click("#detailBack")
    time.sleep(0.4)
    check("返回按钮：详情 → 设备 Tab", visible("view-devices") and not visible("view-device"), pg.url)

    # 2b) 滚动位置还原（用 JS click 避免 Playwright 自动滚动干扰）
    pg.evaluate("() => window.scrollTo(0, 400)")
    time.sleep(0.25)
    sy_saved = pg.evaluate("() => window.scrollY")
    pg.evaluate("() => document.querySelector('#deviceList .device-row[data-device=\"phone\"]').click()")
    pg.wait_for_selector("#view-device .tile-grid")
    time.sleep(0.3)
    pg.go_back()
    time.sleep(0.55)
    sy_back = pg.evaluate("() => window.scrollY")
    check("返回手势：设备 Tab 滚动位置还原", abs(sy_back - sy_saved) <= 2 and sy_saved > 50 and visible("view-devices"), "%s -> %s" % (sy_saved, sy_back))

    # 3) Sheet 返回手势：设备详情 -> 动作 Sheet -> 系统返回 -> 回详情
    pg.click('#deviceList .device-row[data-device="msi"]')
    pg.wait_for_selector("#view-device [data-action='msi.shutdown']")
    pg.click("#view-device [data-action='msi.shutdown']")
    pg.wait_for_selector("#sheet:not(.hidden)")
    check("openActionSheet 写入 #sheet", "#sheet" in pg.url and "sheet" == pg.evaluate("() => history.state && history.state.view"), pg.url)
    pg.go_back()
    time.sleep(0.4)
    sheet_hidden = pg.locator("#sheet").evaluate("e => e.classList.contains('hidden')")
    check("返回手势：Sheet → 关闭并留在详情", sheet_hidden and visible("view-device"), pg.url)
    pg.go_back()
    time.sleep(0.4)
    check("再返回：详情 → 设备 Tab", visible("view-devices") and not visible("view-device"), pg.url)

    # 4) Sheet 按钮取消后无悬空历史条目（state 回到 tab）
    pg.click('#deviceList .device-row[data-device="msi"]')
    pg.wait_for_selector("#view-device [data-action='msi.shutdown']")
    pg.click("#view-device [data-action='msi.shutdown']")
    pg.wait_for_selector("#sheet:not(.hidden)")
    pg.click("#sheetCancel")
    time.sleep(0.4)
    st = pg.evaluate("() => history.state")
    check("取消 Sheet 后 history.state 回到 device（无 Sheet 悬空）", pg.locator("#sheet").evaluate("e => e.classList.contains('hidden')") and st and st.get("view") == "device", st)

    # 5) WU 详情：PerfHub 功率调节卡 + 滑块 + 应用/清除
    pg.go_back()
    time.sleep(0.4)
    pg.click('#deviceList .device-row[data-device="wu"]')
    pg.wait_for_selector("#powerCard")
    time.sleep(1.0)
    card_text = pg.inner_text("#powerCard")
    check("WU 详情出现 CPU 功率调节卡（状态/滑块/预设/时长）", all(x in card_text for x in ["CPU 功率调节", "CPU 上限", "实际频率", "可用内存", "立即限频", "100%", "70%", "50%", "45%", "持续", "应用", "清除"]), card_text[:160].replace("\n", " "))
    h_slider = pg.locator("#capRange").evaluate("e => e.getBoundingClientRect().height")
    opts = pg.locator("#capMin option").all_inner_texts()
    check("滑块触控高度≥44px 且时长含'直到清除'", h_slider >= 44 and any("直到清除" in o for o in opts), "h=%s opts=%s" % (h_slider, opts))
    pg.screenshot(path=str(OUT / "13-device-wu-power.png"), full_page=True)

    # 选 70% 预设 + 时长 10 分钟 -> 应用 -> Sheet -> 确认
    pg.click('#powerCard .power-preset-row [data-cap="70"]')
    check("预设 70% 更新滑块/气泡", pg.input_value("#capRange") == "70" and "70%" in pg.inner_text("#capVal"), pg.inner_text("#capVal"))
    pg.select_option("#capMin", "10")
    pg.click("#capApply")
    pg.wait_for_selector("#sheet:not(.hidden)")
    sheet_text = pg.inner_text("#sheetBody")
    check("功率应用 Sheet 显示 70% / 10 分钟", "70%" in sheet_text and "10 分钟" in sheet_text, sheet_text[:120].replace("\n", " "))
    time.sleep(0.3)
    pg.screenshot(path=str(OUT / "14-power-sheet.png"))
    pg.click("#sheetConfirm")
    pg.wait_for_function("document.getElementById('toast').textContent.indexOf('CPU 上限已设为 70%') >= 0", timeout=40000)
    toast1 = pg.inner_text("#toast")
    check("应用 70% 成功 toast", "回读 AC=70% DC=70%" in toast1, toast1)
    time.sleep(1.2)
    now_text = pg.inner_text("#powerCard")
    check("应用后卡片状态更新为 70%（含临时覆盖）", "70%" in pg.inner_text("#psAc") and "70%" in pg.inner_text("#psOverride"), pg.inner_text("#psAc") + " / " + pg.inner_text("#psOverride"))
    pg.screenshot(path=str(OUT / "15-device-wu-70.png"), full_page=True)

    # 清除临时限频 -> 恢复 100%
    pg.click("#capClear")
    pg.wait_for_selector("#sheet:not(.hidden)")
    pg.click("#sheetConfirm")
    pg.wait_for_function("document.getElementById('toast').textContent.indexOf('恢复计划档位') >= 0 || document.getElementById('toast').textContent.indexOf('恢复 100%') >= 0", timeout=40000)
    toast2 = pg.inner_text("#toast")
    expected = plan_cap_now()
    ok_restored = False
    for _ in range(15):
        time.sleep(0.8)
        ac_txt = pg.inner_text("#psAc")
        ov_txt = pg.inner_text("#psOverride")
        if (str(expected) + "%") in ac_txt and ov_txt == "无":
            ok_restored = True
            break
    check("清除临时限频恢复当前计划档位 %d%%" % expected, ok_restored, toast2 + " | " + pg.inner_text("#psAc") + " / " + pg.inner_text("#psOverride"))
    pg.screenshot(path=str(OUT / "16-device-wu-restored.png"), full_page=True)

    browser.close()

R["summary"] = {"pass": len(R["pass"]), "fail": len(R["fail"]), "console_errors": R["console_errors"], "page_errors": R["page_errors"]}
print(json.dumps(R, ensure_ascii=False, indent=1))
(OUT / "ui_polish_report.json").write_text(json.dumps(R, ensure_ascii=False, indent=1), encoding="utf-8")
