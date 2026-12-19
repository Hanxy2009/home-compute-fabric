# -*- coding: utf-8 -*-
"""全面功能检验 · API/安全/调度/云端域（只读优先；不执行重启/关机/夜间启停）。输出 JSON 供混元整理报告。"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:18820"
ADMIN = (ROOT / "data" / "admin.token").read_text(encoding="utf-8").strip()
WORKER = (ROOT / "data" / "worker.token").read_text(encoding="utf-8").strip()
RESULTS = []


def rec(tid, name, ok, detail=""):
    RESULTS.append({"id": tid, "name": name, "ok": bool(ok), "detail": str(detail)[:300]})


def req(method, path, token=ADMIN, body=None, headers=None, timeout=25):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    if headers:
        h.update(headers)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return 0, {"error": str(e)}


def main():
    # ---------- A 认证/权限 ----------
    st, j = req("GET", "/health", token=None)
    rec("A1", "GET /health 免鉴权 200", st == 200 and isinstance(j, dict) and j.get("ok"), "%s %s" % (st, str(j)[:80]))
    st, _ = req("GET", "/api/v1/state", token=None)
    rec("A2", "GET /state 无 token → 401", st == 401, st)
    st, _ = req("GET", "/api/v1/state", token="bad-token")
    rec("A3", "GET /state 错误 token → 401", st == 401, st)
    st, j = req("GET", "/api/v1/state", token=WORKER)
    rec("A4", "worker token 可读 state → 200", st == 200 and isinstance(j, dict), st)
    st, j = req("POST", "/api/v1/actions/wu.night_status", token=WORKER, body={})
    rec("A5", "worker token 调 control 动作 → 403", st == 403, "%s %s" % (st, str(j)[:80]))
    st, _ = req("GET", "/api/v1/metrics/export?since_ts=0&limit=10", token=WORKER)
    rec("A6", "worker token 无 export scope → 403", st == 403, st)
    st, j = req("GET", "/api/v1/bootstrap", token=None)
    rec("A7", "本机直连 /bootstrap → 403", st == 403, "%s %s" % (st, str(j)[:80]))
    st, j = req("GET", "/api/v1/whoami", token=None)
    rec("A8", "本机 /whoami tailnet_trusted=false", st == 200 and isinstance(j, dict) and j.get("tailnet_trusted") is False, str(j)[:120])
    st, j = req("GET", "/api/v1/state", token=ADMIN)
    state = j if isinstance(j, dict) else {}
    devs = {d["id"]: d for d in state.get("devices", [])}
    rec("A9", "admin state 返回 7 设备", st == 200 and set(devs.keys()) == {"wu", "msi", "phone", "pi", "onecloud", "bhouse", "pad8"}, sorted(devs.keys()))
    cons = state.get("consoles") or []
    rec("A10", "既有控制台 4 项健康", len(cons) == 4 and all(c.get("ok") for c in cons), [(c.get("id"), c.get("ok")) for c in cons])
    cloud = state.get("cloud") or {}
    rec("A11", "state.cloud 含 ok/file/verified", cloud.get("ok") is True and bool(cloud.get("file")) and cloud.get("verified") is True, {k: cloud.get(k) for k in ("ok", "file", "verified")})
    wu = devs.get("wu", {})
    wm = wu.get("metrics") or {}
    werr = (wm.get("extra") or {}).get("perf") or {}
    rec("A12", "WU 指标含 cpu/mem_pct/temp/disk + perf", wm.get("cpu") is not None and wm.get("mem_pct") is not None and wm.get("temp") is not None and (wm.get("extra") or {}).get("disk_free_gb") is not None and bool(werr.get("freq") is not None and "watcherAlive" in werr), {"cpu": wm.get("cpu"), "mem_pct": wm.get("mem_pct"), "temp": wm.get("temp"), "perf_keys": list(werr.keys())[:8]})
    rec("A13", "state.policy.wol 含 allowed/reason/window", all(k in (state.get("policy") or {}).get("wol", {}) for k in ("allowed", "reason", "window")), (state.get("policy") or {}).get("wol"))

    # ---------- B 指标 ----------
    for w in ("30m", "1h", "24h", "7d"):
        st, j = req("GET", "/api/v1/metrics?device=wu&window=" + w)
        rec("B1-" + w, "metrics wu %s 非空" % w, st == 200 and isinstance(j, dict) and len(j.get("ts") or []) > 0, "%s pts=%s" % (st, len((j or {}).get("ts") or []) if isinstance(j, dict) else "?"))
    st, _ = req("GET", "/api/v1/metrics?device=wu&window=bad")
    rec("B2", "metrics 非法 window → 400", st == 400, st)
    st, _ = req("GET", "/api/v1/metrics?device=nope&window=1h")
    rec("B3", "metrics 未知设备 → 404", st == 404, st)
    st, j = req("GET", "/api/v1/metrics?device=pad8&window=1h")
    rec("B4", "metrics 离线设备 pad8 返回 200（空序列允许）", st == 200 and isinstance(j, dict), "%s ts=%s" % (st, len((j or {}).get("ts") or [])))
    st, j = req("GET", "/api/v1/metrics/export?since_ts=0&limit=20")
    rec("B5", "admin metrics/export 返回样本", st == 200 and isinstance(j, dict) and j.get("count", 0) > 0, "%s count=%s" % (st, (j or {}).get("count") if isinstance(j, dict) else "?"))

    # ---------- C 只读动作 ----------
    for aid, key in [("wu.night_status", "current_cap"), ("wu.cpu_cap_status", "ac"), ("wu.perf_status", None),
                     ("phone.refresh", None), ("pi.ping", None), ("pi.relay_status", None),
                     ("onecloud.check", None), ("bhouse.probe", None)]:
        st, j = req("POST", "/api/v1/actions/" + aid, body={}, timeout=40)
        ok = st == 200 and isinstance(j, dict) and j.get("ok") is True
        if aid == "bhouse.probe":
            ok = st == 200 and isinstance(j, dict) and "tailnet=" in str(j.get("message"))
        if key and isinstance(j, dict):
            ok = ok and key in (j.get("data") or {})
        rec("C-" + aid, "只读动作 " + aid, ok, "http=%s ok=%s msg=%s" % (st, (j or {}).get("ok") if isinstance(j, dict) else "?", str((j or {}).get("message") if isinstance(j, dict) else j)[:120]))

    # ---------- D 动作闸门 ----------
    st, j = req("POST", "/api/v1/actions/msi.wol", body={})
    rec("D1", "缺 confirm 被拒", isinstance(j, dict) and j.get("ok") is False and "确认" in str(j.get("message")), str(j)[:120])
    st, j = req("POST", "/api/v1/actions/phone.reboot", body={"confirm": "phone.reboot"})
    rec("D2", "<phone> reboot 不存在", isinstance(j, dict) and j.get("ok") is False and "未知动作" in str(j.get("message")), str(j)[:120])
    st, j = req("POST", "/api/v1/actions/wu.collect_now", body={}, headers={"Sec-Fetch-Site": "cross-site"})
    rec("D3", "Sec-Fetch-Site: cross-site → 403", st == 403, "%s %s" % (st, str(j)[:80]))
    st, j = req("POST", "/api/v1/actions/wu.cpu_cap_set", body={"confirm": "wu.cpu_cap_set", "params": {"cap": 73, "minutes": 10}})
    rec("D4", "cap=73 校验拒绝（且不被冷却拦截）", isinstance(j, dict) and j.get("ok") is False and "步进 5" in str(j.get("message")), str(j)[:140])
    st, j = req("POST", "/api/v1/actions/wu.cpu_cap_set", body={"confirm": "wu.cpu_cap_set", "params": {"cap": 70, "minutes": 7}})
    rec("D5", "minutes=7 校验拒绝", isinstance(j, dict) and j.get("ok") is False and "minutes" in str(j.get("message")), str(j)[:140])
    st, j = req("POST", "/api/v1/actions/not.exist", body={"confirm": "not.exist"})
    rec("D6", "未知动作被拒", isinstance(j, dict) and j.get("ok") is False, str(j)[:120])
    st, j = req("POST", "/api/v1/actions/msi.wol", body={"confirm": "msi.wol"}, timeout=25)
    msg = str((j or {}).get("message") if isinstance(j, dict) else j)
    if time.localtime().tm_hour >= 23 or time.localtime().tm_hour < 6:
        rec("D7", "禁开窗口内 msi.wol 被拒绝（零发包）", isinstance(j, dict) and j.get("ok") is False and ("禁开机窗口" in msg or "禁开" in msg), msg[:140])
    else:
        rec("D7", "窗口外 msi.wol 执行（非阻塞）", isinstance(j, dict) and j.get("ok") is True and "已发送" in msg, msg[:140])

    # ---------- E CPU 限频闭环（适配夜间控制器存活） ----------
    st, ps = req("GET", "/api/v1/perfhub/status")
    watcher = bool((ps or {}).get("watcherAlive")) if isinstance(ps, dict) else False
    rec("E0", "perfhub/status 可达", st == 200 and isinstance(ps, dict), {k: (ps or {}).get(k) for k in ("ac", "dc", "watcherAlive", "perfhub_online")} if isinstance(ps, dict) else st)
    st, j = req("POST", "/api/v1/actions/wu.cpu_cap_set", body={"confirm": "wu.cpu_cap_set", "params": {"cap": 70, "minutes": 0}}, timeout=25)
    ok_set = isinstance(j, dict) and j.get("ok") is True and (j.get("data") or {}).get("ac") == 70 and (j.get("data") or {}).get("dc") == 70 and "直到清除" in str(j.get("message"))
    rec("E1", "CPU 上限设 70% 直到清除（回读 70/70）", ok_set, str(j)[:220])
    st, ps2 = req("GET", "/api/v1/perfhub/status")
    ov = (ps2 or {}).get("override") if isinstance(ps2, dict) else None
    rec("E2", "override 落盘且远期（>1e8 秒）", (ps2 or {}).get("ac") == 70 and bool(ov) and ov.get("cap") == 70 and (ov.get("remaining_s") or 0) > 100000000, {"ac": (ps2 or {}).get("ac"), "override": ov})
    st, j = req("POST", "/api/v1/actions/wu.cpu_cap_clear", body={"confirm": "wu.cpu_cap_clear"}, timeout=25)
    rec("E3", "清除临时覆盖成功", isinstance(j, dict) and j.get("ok") is True, str(j)[:200])
    # 清除后立即回写当前计划档位（power_policy phases；窗口外 100%），不依赖控制器重放
    sys.path.insert(0, str(ROOT))
    try:
        import perfhub_client as _pc
        plan = _pc._plan_cap_now()
    except Exception:
        plan = 100
    t0 = time.time()
    deadline = t0 + 10
    ac_now = dc_now = None
    ov_now = "?"
    while time.time() < deadline:
        st, psx = req("GET", "/api/v1/perfhub/status")
        if isinstance(psx, dict):
            ac_now, dc_now = psx.get("ac"), psx.get("dc")
            ov_now = psx.get("override")
            if ac_now == plan and dc_now == plan and not ov_now:
                break
        time.sleep(0.8)
    took = round(time.time() - t0, 1)
    rec("E4", "清除后立即恢复当前计划档位（plan=%d%%，控制器%s，≤10s）" % (plan, "存活" if watcher else "未运行"),
        ac_now == plan and dc_now == plan and not ov_now and took <= 10.0,
        "plan=%s watcher=%s took=%ss ac=%s dc=%s override=%s" % (plan, watcher, took, ac_now, dc_now, ov_now))
    # 审计带 via
    st, aud = req("GET", "/api/v1/audit?limit=20")
    hits = [a for a in (aud.get("audit") or []) if a.get("action", "").startswith("wu.cpu_cap") and (a.get("detail") or {}).get("phase") == "outcome"]
    rec("E5", "审计 outcome 记录 via", st == 200 and len(hits) > 0 and any((h.get("detail") or {}).get("via") in ("perfhub", "fallback") for h in hits), [(h.get("action"), (h.get("detail") or {}).get("via"), h.get("ok")) for h in hits[:4]])

    # ---------- F 算力任务 ----------
    marker = "audit-api-" + str(int(time.time()))
    st, j = req("POST", "/api/v1/jobs", body={"title": "审计 API 任务", "target": "pi", "script": "echo %s; hostname" % marker, "timeout_s": 30})
    jid = (j or {}).get("job", {}).get("id") if isinstance(j, dict) else None
    rec("F1", "提交 Pi 任务", st == 200 and bool(jid), str(j)[:180])
    done = False
    res = None
    if jid:
        for _ in range(30):
            time.sleep(2)
            st, jj = req("GET", "/api/v1/jobs/" + jid)
            if isinstance(jj, dict) and jj.get("status") in ("done", "failed"):
                done = jj.get("status") == "done"
                res = jj
                break
    ok_stdout = bool(res and res.get("status") == "done" and marker in ((res.get("result") or {}).get("stdout") or ""))
    rec("F2", "Pi 任务完成并回传 stdout", ok_stdout, {"status": (res or {}).get("status"), "claimed_by": (res or {}).get("claimed_by"), "executed_on": ((res or {}).get("result") or {}).get("extra", {}).get("executed_on"), "stdout": ((res or {}).get("result") or {}).get("stdout", "")[:60]})
    key = "audit-idem-" + str(int(time.time()))
    st, j1 = req("POST", "/api/v1/jobs", body={"title": "幂等 A", "target": "pad8", "script": "echo a", "idempotency_key": key})
    st2, j2 = req("POST", "/api/v1/jobs", body={"title": "幂等 B", "target": "pad8", "script": "echo b", "idempotency_key": key})
    rec("F3", "idempotency_key 幂等（返回同一任务）", isinstance(j1, dict) and isinstance(j2, dict) and j2.get("duplicate") is True and j1.get("job", {}).get("id") == j2.get("job", {}).get("id"), {"j1": (j1 or {}).get("job", {}).get("id") if isinstance(j1, dict) else None, "dup": (j2 or {}).get("duplicate") if isinstance(j2, dict) else None})
    st, j = req("POST", "/api/v1/jobs", body={"title": "bad", "target": "phone", "script": "reboot"})
    rec("F4", "任务脚本禁词被拒（400）", st == 400, "%s %s" % (st, str(j)[:120]))
    st, j = req("POST", "/api/v1/jobs", body={"title": "bad", "target": "nope", "script": "echo hi"})
    rec("F5", "非法 target 被拒（400）", st == 400, "%s %s" % (st, str(j)[:120]))
    st, j = req("POST", "/api/v1/jobs", body={"title": "取消审计", "target": "pad8", "script": "echo cancel-me", "timeout_s": 10})
    cid = (j or {}).get("job", {}).get("id") if isinstance(j, dict) else None
    st, jc = req("POST", "/api/v1/jobs/%s/cancel" % cid) if cid else (0, {})
    st2, jget = req("GET", "/api/v1/jobs/%s" % cid) if cid else (0, {})
    rec("F6", "取消排队任务 → cancelled", bool(cid) and isinstance(jget, dict) and jget.get("status") == "cancelled", {"cancel_http": st, "status": (jget or {}).get("status") if isinstance(jget, dict) else None})
    st, _ = req("GET", "/api/v1/jobs/job-not-exist")
    rec("F7", "未知 job → 404", st == 404, st)
    st, j = req("GET", "/api/v1/jobs?limit=5")
    ws = {w.get("worker_id"): w for w in (j or {}).get("workers", [])} if isinstance(j, dict) else {}
    rec("F8", "workers 含 wu-relay 与 pi-agent", "wu-relay" in ws and "pi-agent" in ws and bool(ws.get("pi-agent", {}).get("online")), [(k, v.get("online"), v.get("status")) for k, v in ws.items()])

    # ---------- G 云端汇总 ----------
    st, j = req("POST", "/api/v1/cloud/sync", body={}, timeout=30)
    okc = isinstance(j, dict) and j.get("ok") is True and bool((j.get("data") or {}).get("file")) and (j.get("data") or {}).get("verified") is True
    fname = (j.get("data") or {}).get("file") if isinstance(j, dict) else None
    rec("G1", "立即云同步上传+回读校验", okc, str(j)[:220])
    if fname:
        try:
            url = "http://<lan-ip>:8097/dl?path=" + urllib.parse.quote("/devices/console/" + fname)
            with urllib.request.urlopen(url, timeout=8) as r:
                body = json.loads(r.read().decode("utf-8", errors="replace"))
            exp_ids = {"wu", "msi", "phone", "pi", "onecloud", "bhouse", "pad8"}
            rec("G2", "玩客云回读本次快照（含全部 7 设备，离线标 seen:false）", body.get("schema") == "zongkongtai.snapshot.v1" and set((body.get("devices") or {}).keys()) == exp_ids and isinstance(body.get("recent"), list) and any(v.get("seen") is False for v in (body.get("devices") or {}).values()), {"schema": body.get("schema"), "devices": list((body.get("devices") or {}).keys()), "seen_false": [k for k, v in (body.get("devices") or {}).items() if v.get("seen") is False], "recent": len(body.get("recent") or [])})
        except Exception as e:
            rec("G2", "玩客云回读本次快照", False, str(e)[:140])
    else:
        rec("G2", "玩客云回读本次快照", False, "no file name")

    fails = [r for r in RESULTS if not r["ok"]]
    out = {"audit": "api/security/jobs/cloud", "ts": int(time.time()), "total": len(RESULTS), "pass": len(RESULTS) - len(fails), "fail": len(fails), "fails": fails, "results": RESULTS}
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "audit_api.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"total": out["total"], "pass": out["pass"], "fail": out["fail"], "fails": [f["id"] + ":" + f["name"] + " :: " + f["detail"][:100] for f in fails]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    import urllib.parse
    main()
