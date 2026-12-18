# -*- coding: utf-8 -*-
"""全面功能检验 · 运维/配置/文档一致性/安全域。输出 JSON。"""
import json
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WS = Path(r"<home>\.zcode\workspace\draft-75021169-ca2d-4d3e-9fd8-d6db2366acb2")
SKILL = Path(r"<home>\.zcode\skills\zongkongtai-console\SKILL.md")
RESULTS = []


def rec(tid, name, ok, detail=""):
    RESULTS.append({"id": tid, "name": name, "ok": bool(ok), "detail": str(detail)[:300]})


def main():
    admin = (ROOT / "data" / "admin.token").read_text(encoding="utf-8").strip()
    worker = (ROOT / "data" / "worker.token").read_text(encoding="utf-8").strip()

    # ---- 文件完整性 ----
    files = {
        "README.md": ROOT / "README.md", "docs/API.md": ROOT / "docs" / "API.md",
        "docs/DEVICE-ONBOARDING.md": ROOT / "docs" / "DEVICE-ONBOARDING.md",
        "docs/USER-GUIDE.md": ROOT / "docs" / "USER-GUIDE.md",
        "scripts/start_console.vbs": ROOT / "scripts" / "start_console.vbs",
        "scripts/start_console.cmd": ROOT / "scripts" / "start_console.cmd",
        "skill": SKILL,
    }
    missing = [k for k, p in files.items() if not p.exists() or p.stat().st_size == 0]
    rec("O1", "关键文档/脚本文件齐全非空", not missing, {"missing": missing})
    startup = Path(r"<home>\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\Zongkongtai_Console.vbs")
    same = startup.exists() and startup.read_text(encoding="utf-8") == (ROOT / "scripts" / "start_console.vbs").read_text(encoding="utf-8")
    rec("O2", "Startup 自启 VBS 存在且与源一致", same, str(startup))

    # ---- 文档 vs 动作注册表一致性 ----
    sys.path.insert(0, str(ROOT))
    import actions as actmod
    api_txt = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    doc = api_txt + "\n" + readme
    ids = [a["id"] for a in actmod.ACTIONS]
    missing_ids = [i for i in ids if i not in doc]
    stale = [x for x in ("wu.cpu_cap_100", "wu.cpu_cap_70", "wu.cpu_cap_50") if x in doc]
    rec("O3", "文档覆盖全部动作且无已移除旧动作", not missing_ids and not stale, {"missing": missing_ids, "stale": stale})
    endpoints = ["/api/v1/state", "/api/v1/metrics", "/api/v1/jobs", "/api/v1/worker/claim", "/api/v1/ingest",
                 "/api/v1/bootstrap", "/api/v1/perfhub/status", "/api/v1/cloud/sync", "/api/v1/audit", "/api/v1/whoami"]
    miss_ep = [e for e in endpoints if e not in api_txt]
    rec("O4", "API.md 覆盖关键端点", not miss_ep, {"missing": miss_ep})

    # ---- 密钥不泄漏 ----
    scan_paths = [ROOT / "README.md", ROOT / "docs" / "API.md", ROOT / "docs" / "USER-GUIDE.md",
                  ROOT / "docs" / "DEVICE-ONBOARDING.md", SKILL]
    scan_paths += list((WS / "evidence").glob("*.md")) + list(WS.glob("复盘*.md"))
    leak = []
    for p in scan_paths:
        try:
            t = p.read_text(encoding="utf-8", errors="ignore")
            if admin in t or worker in t:
                leak.append(str(p))
        except Exception:
            pass
    rec("O5", "文档/证据/skill 无明文令牌", not leak, leak[:5])
    tokens_json = (ROOT / "data" / "tokens.json").read_text(encoding="utf-8")
    rec("O6", "tokens.json 仅存 sha256 无明文", admin not in tokens_json and worker not in tokens_json and "sha256" in tokens_json, "len=%d" % len(tokens_json))

    # ---- 配置与当前状态 ----
    pol = json.loads((Path(r"<home>\bin\power_policy.json")).read_text(encoding="utf-8"))
    cn = pol.get("cpu_night") or {}
    phases = cn.get("phases") or []
    rec("O7", "power_policy phases 合法（23-00:20=100, 00:20-06:40=50）" if len(phases) == 2 else "power_policy phases 存在",
        any(p.get("start") == "23:00" and p.get("end") == "00:20" and p.get("cap") == 100 for p in phases) and any(p.get("start") == "00:20" and p.get("end") == "06:40" and p.get("cap") == 50 for p in phases), phases)
    import perfhub_client as pc
    ac, dc = pc._read_cap()
    rec("O8", "当前 CPU 上限 100/100、无残留 override", ac == 100 and dc == 100 and pc._read_override_file() is None, {"ac": ac, "dc": dc, "override": pc._read_override_file(), "watcher": pc._watcher_alive()})
    rec("O9", "manual_cap.json 不存在", not Path(r"<home>\bin\nightmode\state\manual_cap.json").exists())

    # ---- DB 完整性 ----
    db = sqlite3.connect(str(ROOT / "data" / "console.db"))
    try:
        integ = db.execute("PRAGMA integrity_check").fetchone()[0]
        n_s = db.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
        n_d = db.execute("SELECT COUNT(DISTINCT device) FROM samples").fetchone()[0]
        n_j = db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        n_a = db.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        n_w = db.execute("SELECT COUNT(*) FROM workers").fetchone()[0]
        rec("O10", "SQLite integrity_check=ok 且有采样/任务/审计数据", integ == "ok" and n_s > 0 and n_d >= 5 and n_j > 0 and n_a > 0, {"integrity": integ, "samples": n_s, "devices": n_d, "jobs": n_j, "audit": n_a, "workers": n_w})
    finally:
        db.close()
    hist = ROOT / "data" / "cloud_history.jsonl"
    n_hist = sum(1 for _ in hist.open(encoding="utf-8")) if hist.exists() else 0
    last_hist = json.loads(hist.read_text(encoding="utf-8").splitlines()[-1]) if n_hist else {}
    rec("O11", "本地云同步历史缓冲存在且最新含设备", n_hist > 0 and len(last_hist.get("devices") or {}) >= 1, {"lines": n_hist, "devices": list((last_hist.get("devices") or {}).keys())})

    # ---- 日志 ----
    log = ROOT / "data" / "server.log"
    tail = ""
    if log.exists():
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-80:])
    # ClientDisconnect=客户端中断（预期噪声）；仅真实服务端异常判失败
    blocks = tail.split("Traceback (most recent call last)")
    badlog = ("Internal Server Error" in tail) or any("ClientDisconnect" not in b for b in blocks[1:])
    rec("O12", "server.log 最近 80 行无 Traceback/500", not badlog, tail[-200:].replace("\n", " | ") if badlog else "clean")

    # ---- 进程/端口/服务 ----
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-NetTCPConnection -State Listen -LocalPort 18820,8897 -ErrorAction SilentlyContinue | Select-Object LocalAddress,LocalPort,OwningProcess | ConvertTo-Json -Compress"],
                           capture_output=True, timeout=20)
        conns = json.loads((r.stdout or b"[]").decode("utf-8", errors="replace") or "[]")
        if isinstance(conns, dict):
            conns = [conns]
    except Exception:
        conns = []
    ports = {(c.get("LocalAddress"), c.get("LocalPort")) for c in conns if isinstance(c, dict)}
    rec("O13", "18820 仅本机监听 & 8897 PerfHub 监听", ("127.0.0.1", 18820) in ports and any(p[1] == 8897 for p in ports), sorted(ports))
    # tailscale serve
    ts_exe = r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        r = subprocess.run([ts_exe, "serve", "status"], capture_output=True, timeout=15)
        so = (r.stdout or b"").decode("utf-8", errors="replace")
        ok_ts = "10003" in so and "127.0.0.1:18820" in so and "tailnet only" in so and "Funnel on" not in so.split("10003")[1][:200]
        rec("O14", "tailscale serve 10003→18820 且 tailnet only", ok_ts, so[-260:].replace("\n", " | "))
    except Exception as e:
        rec("O14", "tailscale serve 10003→18820 且 tailnet only", False, str(e)[:120])
    # hub memory & free memory
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "$p=(Get-NetTCPConnection -State Listen -LocalPort 18820 | Select-Object -First 1).OwningProcess; $ws=[int][math]::Round((Get-Process -Id $p).WS/1MB); $free=[int][math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024); Write-Output (\"{0}|{1}\" -f $ws,$free)"],
                           capture_output=True, timeout=20)
        out = (r.stdout or b"").decode("utf-8", errors="replace").strip().split("|")
        ws_mb, free_mb = (float(out[0]), float(out[1])) if len(out) == 2 else (None, None)
    except Exception:
        ws_mb, free_mb = None, None
    rec("O15", "hub 进程内存 ≤150MB", ws_mb is not None and ws_mb <= 150, {"ws_mb": ws_mb, "free_mb": free_mb})

    # ---- 云端快照回读 ----
    try:
        data = json.loads((ROOT / "data" / "console.db").exists() and "{}" or "{}")
        import urllib.parse
        st = json.loads(urllib.request.urlopen("http://127.0.0.1:18820/api/v1/state", timeout=1).read()) if False else None
    except Exception:
        pass
    try:
        tok = admin
        req = urllib.request.Request("http://127.0.0.1:18820/api/v1/state", headers={"Authorization": "Bearer " + tok})
        st = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
        c = st.get("cloud") or {}
        f = c.get("file")
        ok_read = False
        detail = {"cloud": {k: c.get(k) for k in ("ok", "file", "verified")}}
        if f:
            u = "http://<lan-ip>:8097/dl?path=" + urllib.parse.quote("/devices/console/" + f)
            body = json.loads(urllib.request.urlopen(u, timeout=8).read().decode("utf-8", errors="replace"))
            ok_read = body.get("schema") == "zongkongtai.snapshot.v1" and len(body.get("devices") or {}) >= 1
            detail.update({"schema": body.get("schema"), "devices": list((body.get("devices") or {}).keys())})
        rec("O16", "state.cloud 指向的快照可在玩客云回读", c.get("ok") is True and c.get("verified") is True and ok_read, detail)
    except Exception as e:
        rec("O16", "state.cloud 指向的快照可在玩客云回读", False, str(e)[:140])

    # ---- 前端缓存策略提示 ----
    sw = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")
    cache_ver = re.search(r"CACHE\s*=\s*['\"]([^'\"]+)", sw)
    mtime_app = time.strftime("%Y-%m-%d %H:%M", time.localtime((ROOT / "static" / "app.js").stat().st_mtime))
    sw_ok = bool(cache_ver) and ("network-first" in sw or "networkFirst" in sw or (cache_ver.group(1) not in ("zongkongtai-v1",)))
    rec("O17", "sw.js 缓存版本已递增或对静态资源 network-first（防旧 JS 滞留）", sw_ok, {"cache": cache_ver.group(1) if cache_ver else None, "app.js_mtime": mtime_app, "cache_first": "hit || net" in sw})

    fails = [r for r in RESULTS if not r["ok"]]
    out = {"audit": "ops/config/docs/security", "ts": int(time.time()), "total": len(RESULTS), "pass": len(RESULTS) - len(fails), "fail": len(fails), "fails": fails, "results": RESULTS}
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "audit_ops.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"total": out["total"], "pass": out["pass"], "fail": out["fail"], "fails": [f["id"] + ":" + f["name"] + " :: " + f["detail"] for f in fails]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
