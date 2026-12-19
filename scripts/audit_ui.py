# -*- coding: utf-8 -*-
"""全面功能检验 · 前端/PWA/交互域。输出 JSON（含自有检查 + 三套回归报告摘要）。"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:18820"
TOKEN = (ROOT / "data" / "admin.token").read_text(encoding="utf-8").strip()
SHOTS = Path(r"<home>\.zcode\workspace\draft-75021169-ca2d-4d3e-9fd8-d6db2366acb2\shots")
RESULTS = []


def rec(tid, name, ok, detail=""):
    RESULTS.append({"id": tid, "name": name, "ok": bool(ok), "detail": str(detail)[:300]})


def run_script(name, timeout=420):
    try:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / name)], cwd=str(ROOT),
                           capture_output=True, timeout=timeout)
        return r.returncode, (r.stdout or b"").decode("utf-8", errors="replace"), (r.stderr or b"").decode("utf-8", errors="replace")[-500:]
    except Exception as e:
        return -1, "", str(e)


def main():
    console_errors = []
    page_errors = []

    # ---------- PWA static assets ----------
    for p, name in [("/manifest.webmanifest", "manifest"), ("/sw.js", "sw.js"), ("/static/icons/icon-192.png", "icon-192"), ("/static/icons/icon-512.png", "icon-512"), ("/static/echarts.min.js", "echarts")]:
        try:
            with urllib.request.urlopen(BASE + p, timeout=8) as r:
                body = r.read()
                ok = r.status == 200 and len(body) > 0
                if p == "/manifest.webmanifest":
                    j = json.loads(body.decode("utf-8"))
                    ok = ok and j.get("display") == "standalone" and len(j.get("icons") or []) >= 2 and bool(j.get("name"))
                rec("U1-" + name, "PWA 资源 " + name + " 可访问", ok, "http=%s bytes=%s" % (r.status, len(body)))
        except Exception as e:
            rec("U1-" + name, "PWA 资源 " + name + " 可访问", False, str(e)[:120])

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
        pg = ctx.new_page()
        pg.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: page_errors.append(str(e)))
        pg.goto(BASE + "/?token=" + TOKEN, wait_until="networkidle", timeout=30000)
        pg.wait_for_selector("#deviceGrid .device-card", timeout=15000)
        time.sleep(0.8)

        # 登录/主界面
        rec("U2", "本地 token 登录后进入主界面", pg.locator("#app").evaluate("e=>!e.classList.contains('hidden')") and pg.locator("#deviceGrid .device-card").count() == 7, "cards=%d" % pg.locator("#deviceGrid .device-card").count())

        # Service Worker 注册
        try:
            sw_state = pg.evaluate("""async () => {
              if (!('serviceWorker' in navigator)) return 'unsupported';
              try { const reg = await Promise.race([navigator.serviceWorker.ready, new Promise((_,rej)=>setTimeout(()=>rej(new Error('timeout')),6000))]); return reg && reg.active ? 'active' : 'registered'; } catch(e) { return 'err:' + e.message; }
            }""")
            rec("U3", "Service Worker 注册/激活", str(sw_state).startswith("active"), sw_state)
        except Exception as e:
            rec("U3", "Service Worker 注册/激活", False, str(e)[:120])

        # 7 设备详情逐一遍历（从首页卡片进入，返回回首页）
        homes = []
        for did in ["wu", "msi", "phone", "pi", "onecloud", "bhouse", "pad8"]:
            try:
                pg.evaluate("(id) => { const el=document.querySelector('#deviceGrid .device-card[data-device=\"'+id+'\"]'); if(el) el.click(); }", did)
                pg.wait_for_selector("#view-device .detail-title", timeout=8000)
                time.sleep(0.35)
                title = pg.inner_text("#view-device .detail-title")
                detail_ok = pg.locator("#view-device").evaluate("e=>e.classList.contains('active')")
                overflow = pg.evaluate("() => ({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
                extra_ok = True
                if did == "wu":
                    extra_ok = pg.locator("#powerCard").count() == 1
                if did == "msi":
                    txt = pg.inner_text("#view-device")
                    extra_ok = ("WOL 开机" in txt and "关机 MSI" in txt and pg.locator("#view-device .action-btn.danger").count() >= 1)
                if did == "phone":
                    txt = pg.inner_text("#view-device")
                    btns = [b.inner_text() for b in pg.locator("#view-device .action-btn").all()]
                    extra_ok = ("严禁 reboot/poweroff/fastboot" in txt) and not any(("重启" in b or "关机" in b or "reboot" in b.lower()) for b in btns)
                homes.append(did)
                ok = detail_ok and overflow["sw"] <= overflow["iw"] + 1 and extra_ok
                rec("U4-" + did, "设备详情渲染：" + did, ok, {"title": title.replace("\n", " / ")[:50], "sw/iw": (overflow["sw"], overflow["iw"]), "extra": extra_ok})
                # 返回首页（系统返回）
                pg.go_back()
                time.sleep(0.35)
                if not pg.locator("#view-home").evaluate("e=>e.classList.contains('active')"):
                    # 兜底：点首页 Tab
                    pg.click('.tab[data-tab="home"]')
                    time.sleep(0.25)
            except Exception as e:
                rec("U4-" + did, "设备详情渲染：" + did, False, str(e)[:140])
                try:
                    pg.click('.tab[data-tab="home"]')
                except Exception:
                    pass

        # 监控页：每设备选择 + 空数据提示 + 指标/窗口切换
        pg.click('.tab[data-tab="monitor"]')
        pg.wait_for_selector("#chart canvas", timeout=15000)
        time.sleep(0.8)
        mon_results = []
        for did in ["wu", "msi", "phone", "pi", "onecloud", "bhouse", "pad8"]:
            try:
                pg.click('#monDeviceChips [data-mon-dev="%s"]' % did)
                time.sleep(0.9)
                empty_visible = pg.locator("#chartEmpty").evaluate("e=>!e.classList.contains('hidden')")
                has_canvas = pg.locator("#chart canvas").count() > 0
                mon_results.append((did, empty_visible, has_canvas))
            except Exception as e:
                mon_results.append((did, "err", str(e)[:60]))
        # 无指标设备应显示空提示（bhouse/pad8 必为空；onecloud 只有状态无指标也应空提示）
        no_metric_ok = all(e is True for did, e, c in mon_results if did in ("bhouse", "pad8"))
        rec("U5", "监控无数据设备显示空态提示（bhouse/pad8）", no_metric_ok, mon_results)
        rec("U5b", "监控 onecloud（仅状态无指标）应显示空态提示", any(d == "onecloud" and e is True for d, e, c in mon_results), [x for x in mon_results if x[0] == "onecloud"])
        # 指标最多 3 个
        pg.click('#monDeviceChips [data-mon-dev="wu"]')
        time.sleep(0.7)
        for k in ["temp", "gpu"]:
            pg.click('#monMetricChips [data-mon-metric="%s"]' % k)
            time.sleep(0.3)
        pg.click('#monMetricChips [data-mon-metric="gpu_temp"]')
        time.sleep(0.5)
        active_metrics = pg.locator('#monMetricChips .chip-btn.active').count()
        rec("U6", "监控指标最多叠加 3 个", active_metrics == 3, "active=%d" % active_metrics)
        # 窗口切换 1h/24h/7d
        win_ok = True
        win_detail = []
        for w in ["24h", "7d", "1h"]:
            pg.click('#monWindowChips [data-mon-window="%s"]' % w)
            time.sleep(0.8)
            legend = pg.inner_text("#chartLegend")
            win_detail.append((w, "共" in pg.inner_text("#chartStats")))
            win_ok = win_ok and ("(" in legend)
        rec("U7", "监控时间窗 1h/24h/7d 切换正常", win_ok, win_detail)

        # 监控芯片高度（监控视图激活时量）
        mon_chip_h = []
        for sel in ["#monDeviceChips .chip-btn", "#monMetricChips .chip-btn", "#monWindowChips .chip-btn"]:
            try:
                if pg.locator(sel).count():
                    mon_chip_h.append((sel, round(pg.locator(sel).first.evaluate("e=>e.getBoundingClientRect().height"), 1)))
            except Exception:
                pass

        # 任务页：UI 提交 + 取消按钮存在性
        pg.click('.tab[data-tab="tasks"]')
        pg.wait_for_selector("#taskForm")
        time.sleep(0.8)
        # 通过页面 API 建一条排队任务（target=pad8 无 worker 会领取），验证取消按钮与取消动作
        cancel_ok = False
        has_cancel = False
        detail_u9 = {}
        try:
            pg.evaluate("""async () => {
              const tok = localStorage.getItem('zk_token');
              await fetch('/api/v1/jobs', {method:'POST', headers:{'Content-Type':'application/json','Authorization':'Bearer '+tok}, body: JSON.stringify({title:'审计取消用任务', target:'pad8', script:'echo queued-wait', timeout_s:10})});
            }""")
            pg.click('#tasksRefresh')
            time.sleep(0.9)
            has_cancel = pg.locator('#taskList [data-cancel]').count() > 0
            if has_cancel:
                pg.locator('#taskList [data-cancel]').first.click()
                time.sleep(1.0)
                cancel_ok = '已取消' in pg.inner_text('#taskList')
            detail_u9 = {"controls": pg.locator('#taskList [data-cancel]').count(), "cancelled": cancel_ok}
        except Exception as e:
            detail_u9 = {"error": str(e)[:120]}
        rec("U9", "任务卡提供取消按钮且可取消排队任务", has_cancel and cancel_ok, detail_u9)
        marker = "audit-ui-" + str(int(time.time()))
        pg.fill("#taskTitle", "审计 UI 任务")
        pg.select_option("#taskTarget", "pi")
        pg.fill("#taskScript", "echo %s; hostname" % marker)
        pg.fill("#taskTimeout", "30")
        pg.click('#taskForm button[type="submit"]')
        pg.wait_for_function("document.getElementById('taskMsg').textContent.indexOf('已提交') >= 0", timeout=10000)
        ui_job_ok = False
        for _ in range(30):
            time.sleep(2)
            t = pg.inner_text("#taskList")
            if marker in t and "已完成" in t:
                ui_job_ok = True
                break
        rec("U10", "UI 提交任务 → Pi 完成回传", ui_job_ok, {"submit": pg.inner_text("#taskMsg")[:60], "marker_in_list": marker in pg.inner_text("#taskList"), "done_in_list": "已完成" in pg.inner_text("#taskList")})

        # 需要回详情页量 powerCard chip 与滑块高度
        pg.click('.tab[data-tab="devices"]')
        pg.wait_for_selector('#deviceList .device-row[data-device="wu"]')
        pg.click('#deviceList .device-row[data-device="wu"]')
        pg.wait_for_selector("#powerCard")
        time.sleep(0.6)
        chip_h = list(mon_chip_h)
        try:
            chip_h.append(("#powerCard .chip-btn", round(pg.locator("#powerCard .chip-btn").first.evaluate("e=>e.getBoundingClientRect().height"), 1)))
        except Exception:
            pass
        rec("U11", "筛选/预设 chip 触控高度 ≥44px", len(chip_h) > 0 and all(h >= 44 for _, h in chip_h if isinstance(h, (int, float))), chip_h)
        try:
            slider_h = round(pg.locator("#capRange").evaluate("e=>e.getBoundingClientRect().height"), 1)
        except Exception:
            slider_h = None
        tap = {"refresh": round(pg.locator("#refreshBtn").evaluate("e=>e.getBoundingClientRect().height"), 1), "tab": round(pg.locator(".tab").first.evaluate("e=>e.getBoundingClientRect().height"), 1), "slider": slider_h}
        rec("U8", "主要触控目标 ≥44px（refresh/tab/滑块）", all(isinstance(v, (int, float)) and v >= 44 for v in tap.values()), tap)

        rec("U12", "浏览器 console/page 无错误", len(console_errors) == 0 and len(page_errors) == 0, {"console": console_errors[:5], "page": page_errors[:5]})
        browser.close()

    # ---------- 回归三套 ----------
    reg = {}
    for name in ["ui_smoke.py", "ui_interact.py", "ui_polish.py"]:
        rc, out, err = run_script(name)
        try:
            # 从输出找 JSON
            start = out.find("{")
            j = json.loads(out[start:]) if start >= 0 else {}
            if name == "ui_smoke.py":
                ok = bool(j) and not j.get("console_errors") and not j.get("page_errors") and all(c["overflow"]["sw"] <= c["overflow"]["iw"] for c in j.get("checks", []))
                summary = {"views": len(j.get("checks", [])), "console": j.get("console_errors"), "page": j.get("page_errors")}
            else:
                ok = bool(j) and len(j.get("fail", [])) == 0
                summary = {"pass": len(j.get("pass", [])), "fail": len(j.get("fail", [])), "console": j.get("console_errors")}
            reg[name] = {"ok": bool(ok), "rc": rc, "summary": summary}
            rec("R-" + name, "回归脚本 " + name, ok, summary)
        except Exception as e:
            reg[name] = {"ok": False, "rc": rc, "error": str(e)[:120]}
            rec("R-" + name, "回归脚本 " + name, False, "parse error: %s output=%s" % (e, out[-150:]))

    fails = [r for r in RESULTS if not r["ok"]]
    out = {"audit": "ui/pwa/interaction", "ts": int(time.time()), "total": len(RESULTS), "pass": len(RESULTS) - len(fails), "fail": len(fails), "fails": fails, "results": RESULTS, "regression": reg}
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "audit_ui.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"total": out["total"], "pass": out["pass"], "fail": out["fail"], "fails": [f["id"] + ":" + f["name"] + " :: " + f["detail"] for f in fails]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
