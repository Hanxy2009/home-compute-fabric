# -*- coding: utf-8 -*-
"""总控台 hub：FastAPI 单进程（静态 PWA + REST API + SQLite + 采集/云同步/调度线程）。

启动：python app.py   （默认 127.0.0.1:18820；tailscale serve 暴露 HTTPS）
鉴权：Authorization: Bearer <token>（admin/worker，sha256 存 data/tokens.json）
"""
import base64
import datetime
import hashlib
import json
import os
import secrets
import subprocess
import threading
import time
import urllib.request
from typing import Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import actions
import cloud_sync
import config
import db
import perfhub_client
from collectors import remote, wu

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VERSION = "1.0.0"

# ---------------------------------------------------------------- tokens
_token_cache = {}


def ensure_tokens():
    if config.TOKENS_FILE.exists() and config.ADMIN_TOKEN_FILE.exists() and config.WORKER_TOKEN_FILE.exists():
        try:
            return json.loads(config.TOKENS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    admin = "zk_" + secrets.token_urlsafe(24)
    worker = "zkw_" + secrets.token_urlsafe(24)
    rec = {
        "tokens": {
            "admin": {"sha256": hashlib.sha256(admin.encode()).hexdigest(),
                      "scopes": ["read", "control", "job:submit", "job:work", "ingest", "export"]},
            "worker": {"sha256": hashlib.sha256(worker.encode()).hexdigest(),
                       "scopes": ["read", "job:work", "ingest"]},
        }
    }
    config.TOKENS_FILE.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    config.ADMIN_TOKEN_FILE.write_text(admin, encoding="utf-8")
    config.WORKER_TOKEN_FILE.write_text(worker, encoding="utf-8")
    return rec


def lookup_token(tok):
    if not tok:
        return None
    h = hashlib.sha256(tok.encode()).hexdigest()
    rec = _token_cache.get(h)
    return rec


ALL_SCOPES = ["read", "control", "job:submit", "job:work", "ingest", "export"]


_ts_self_ips = {"ts": 0.0, "ips": set()}
_ts_ips_lock = threading.Lock()


def _own_tailscale_ips():
    """本机 tailscale IPv4 集合（600s 缓存；serve 反代在本机 Windows 上以自身 tailscale IP 发起，
    实测 client=<ts-ip> 而非回环，故仅回环判断会误杀手机免登录——offpeak-T01 回归修正）。"""
    now = time.time()
    with _ts_ips_lock:
        if now - _ts_self_ips["ts"] < 600:
            return _ts_self_ips["ips"]
    ips = set()
    try:
        r = subprocess.run([config.TAILSCALE_EXE, "ip", "-4"], capture_output=True, timeout=10)
        for line in (r.stdout or b"").decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if line:
                ips.add(line)
    except Exception:
        pass
    with _ts_ips_lock:
        _ts_self_ips["ts"], _ts_self_ips["ips"] = now, ips
    return ips


def tailnet_trusted(request):
    """经 tailscale serve 反代（仅 tailnet）的请求免 token：
    - 来源必须为：本机回环，或本机自身 tailscale IP（Windows 上 serve 反代实测从自身
      tailscale IP 发起，如 <ts-ip>——tailnet 其他节点 IP 不同，且 hub 只绑回环，
      远端节点既无法直连 18820 也无法伪造来源 IP，offpeak-T01 回归修正）；
    - 带真实 Tailscale 身份头（tailscale-user-login 等，serve 自动注入）→ 信任；
    - 回环 + Host 命中 tailnet 域名（未注入身份头时的兜底）。
    伪造场景封堵：非本机来源携带任何 tailscale-* 头一律 False（T01 安全目标保留）。
    """
    if not config.TRUST_TAILNET:
        return False
    client = request.client.host if request.client else ""
    ident = (request.headers.get("tailscale-user-login")
             or request.headers.get("tailscale-user-name")
             or request.headers.get("tailscale-headers-info"))
    if ident and client in _own_tailscale_ips():
        return True
    if client in ("127.0.0.1", "::1", "localhost"):
        if ident:
            return True
        host = (request.headers.get("host") or "").split(":")[0].lower()
        return host in config.TAILNET_HOSTS
    return False


def require(scope):
    def dep(request: Request, authorization: Optional[str] = Header(None), x_console_token: Optional[str] = Header(None)):
        if tailnet_trusted(request):
            return {"name": "tailnet", "scopes": list(ALL_SCOPES)}
        tok = ""
        if authorization and authorization.lower().startswith("bearer "):
            tok = authorization[7:].strip()
        elif x_console_token:
            tok = x_console_token.strip()
        rec = lookup_token(tok)
        if not rec:
            raise HTTPException(status_code=401, detail="missing or invalid token")
        if scope not in rec.get("scopes", []):
            raise HTTPException(status_code=403, detail="token lacks scope: " + scope)
        return rec
    return dep


# ---------------------------------------------------------------- runtime
class Runtime:
    def __init__(self):
        self.stop = threading.Event()
        self.phone_lock = threading.Lock()

    # ---- collectors
    def collect_wu_now(self):
        try:
            d = wu.collect()
            perf = perfhub_client.status()
            if perf:
                d.setdefault("extra", {})["perf"] = perf
                if perf.get("freq") is not None:
                    d["extra"]["freq_mhz"] = perf.get("freq")
            db.insert_sample("wu", int(time.time()), d)
            return {"ok": True, "message": "已采集 WU: cpu=%s%% mem=%sMB temp=%s°C" % (d.get("cpu"), d.get("mem_used_mb"), d.get("temp")), "data": d}
        except Exception as e:
            return {"ok": False, "message": "采集失败: %s" % e}

    def cloud_sync_now(self):
        r = cloud_sync.sync_once(force=True)
        return {"ok": r.get("ok"), "message": r.get("detail"), "data": r}

    def _loop(self, name, fn, interval):
        while not self.stop.is_set():
            t0 = time.time()
            try:
                fn()
            except Exception as e:
                try:
                    db.kv_set("loop_error_" + name, {"ts": int(t0), "error": str(e)[:300]})
                except Exception:
                    pass
            dur = time.time() - t0
            self.stop.wait(max(1.0, interval - dur))

    def wu_loop(self):
        self.collect_wu_now()

    def msi_loop(self):
        d = remote.collect_msi()
        if d:
            db.insert_sample("msi", int(time.time()), d)
            db.kv_set("msi_state", {"ts": int(time.time()), "ok": True, "error": ""})
        else:
            prev = db.kv_get("msi_state", {}) or {}
            db.kv_set("msi_state", {"ts": prev.get("ts", 0), "last_try": int(time.time()), "ok": False, "error": "ssh/collect failed"})

    def pi_loop(self):
        d = remote.collect_pi()
        if d:
            db.insert_sample("pi", int(time.time()), d)
            db.kv_set("pi_state", {"ts": int(time.time()), "ok": True})
        else:
            db.kv_set("pi_state", {"ts": db.kv_get("pi_state", {}).get("ts", 0), "last_try": int(time.time()), "ok": False})

    def phone_loop(self):
        h = remote.phone_cloud_health()
        if h:
            src_ts = None
            try:
                ts = h.get("ts") or ""
                src_ts = int(datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp())
            except Exception:
                pass
            db.kv_set("phone_cloud", {"data": h, "fetched": int(time.time()), "src_ts": src_ts})
        d = remote.collect_phone()
        if d:
            if h:
                d["extra"].update({
                    "source": "ssh+cloud", "battery_pct": (h.get("battery") or {}).get("level"),
                    "services": h.get("services"), "wifi": h.get("wifi"), "cloud_ts": h.get("ts"),
                })
            db.insert_sample("phone", int(time.time()), d)
        elif h:
            # SSH 抖动时用云端心跳保活，指标留空
            db.insert_sample("phone", int(time.time()), {
                "cpu": None, "mem_used_mb": None, "mem_total_mb": None, "temp": (h.get("battery") or {}).get("temp_c"),
                "gpu": None, "gpu_temp": None,
                "extra": {"source": "onecloud_heartbeat", "battery_pct": (h.get("battery") or {}).get("level"),
                          "battery_status": (h.get("battery") or {}).get("status"),
                          "services": h.get("services"), "wifi": h.get("wifi"), "cloud_ts": h.get("ts"),
                          "note": "SSH 未连通，指标来自玩客云心跳"},
                "meta": {"cpu": "Snapdragon 870", "mem_gb": 8},
            })

    def onecloud_loop(self):
        d = remote.collect_onecloud()
        if d:
            db.insert_sample("onecloud", int(time.time()), d)
        peers = remote.tailscale_peers(force=True)
        db.kv_set("tailscale", {"ts": int(time.time()), "peers": peers})
        # 既有控制台健康
        consoles = []
        try:
            # 上游(MSI)关机时 qwen4api /health 首次探测会阻塞约 10s 再返回 upstream_up:false（网关本身在线）
            st, body = remote._http_get(config.QWEN4_HEALTH, timeout=13)
            j = json.loads(body) if st == 200 else {}
            gw_up = bool(j.get("service") == "qwen4api")
            up_up = bool(j.get("upstream_up"))
            if gw_up:
                detail = ("网关在线 · 上游在线 · 队列 %s · 请求 %s" % (j.get("queue_depth"), j.get("requests"))) if up_up else "网关在线 · 上游离线（MSI 关机/未启动）"
            else:
                detail = "不可达"
            consoles.append({
                "id": "qwen4", "name": "Qwen4 控制台", "url": config.QWEN4_ADMIN_URL,
                "desc": "本地 Qwen4 网关 + API 管理台",
                "ok": gw_up, "detail": detail,
            })
        except Exception:
            consoles.append({"id": "qwen4", "name": "Qwen4 控制台", "url": config.QWEN4_ADMIN_URL, "desc": "本地 Qwen4 网关 + API 管理台", "ok": False, "detail": "不可达"})
        try:
            st, _ = remote._http_get(config.ONECLOUD_BASE + "/api/devices", timeout=4)
            gst, _ = remote._http_get("http://<lan-ip>:9091/", timeout=4)
            consoles.append({
                "id": "onecloud", "name": "玩客云 API/门户", "url": config.ONECLOUD_GATEWAY_URL,
                "desc": "统一网关 19 面板 + filehub 文件通道",
                "ok": st == 200 and gst == 200, "detail": "网关 %s · filehub %s" % (gst, st),
            })
        except Exception:
            consoles.append({"id": "onecloud", "name": "玩客云 API/门户", "url": config.ONECLOUD_GATEWAY_URL, "desc": "统一网关 19 面板 + filehub 文件通道", "ok": False, "detail": "不可达"})
        try:
            st, _ = remote._http_get("http://127.0.0.1/", timeout=4)
            consoles.append({"id": "portal", "name": "WU 门户", "url": config.WU_PORTAL_URL, "desc": "rw-portal 接入门户 (:80/:8088)", "ok": st == 200, "detail": "HTTP %s" % st})
        except Exception:
            consoles.append({"id": "portal", "name": "WU 门户", "url": config.WU_PORTAL_URL, "desc": "rw-portal 接入门户 (:80/:8088)", "ok": False, "detail": "不可达"})
        try:
            st, body = remote._http_get(config.HUNYUAN_HEALTH, timeout=4)
            j = json.loads(body) if st == 200 else {}
            consoles.append({"id": "hunyuan", "name": "混元桥", "url": config.HUNYUAN_URL, "desc": "WorkBuddy 混元免费池桥接", "ok": bool(j.get("ok")), "detail": "模型 %s 个" % j.get("models") if j else "不可达"})
        except Exception:
            consoles.append({"id": "hunyuan", "name": "混元桥", "url": config.HUNYUAN_URL, "desc": "WorkBuddy 混元免费池桥接", "ok": False, "detail": "不可达"})
        db.kv_set("consoles_health", {"ts": int(time.time()), "list": consoles})

    def cloud_loop(self):
        cloud_sync.sync_once(force=False)

    # ---- relay scheduler worker（WU 做调度+中转，把任务执行到目标设备）
    RELAY_CAPS = ["pi", "phone", "wu", "any"]

    def relay_loop(self):
        run = threading.current_thread()
        if not getattr(run, "_relay_started", False):
            db.workers_upsert("wu-relay", "relay", self.RELAY_CAPS, "idle", None)
            run._relay_started = True
        while not self.stop.is_set():
            job = None
            try:
                # 若已有在线节点 worker 声明了某目标能力（如 Pi 上的 node_agent），
                # relay 让位给真实设备 worker；节点离线时 relay 自动用 SSH 兜底。
                active_node_caps = set()
                for w in db.workers_list():
                    if w.get("worker_id") != "wu-relay" and w.get("online"):
                        active_node_caps.update(w.get("caps") or [])
                caps = [c for c in self.RELAY_CAPS if c not in active_node_caps] or ["any"]
                job = db.job_claim("wu-relay", caps)
                if not job:
                    db.workers_upsert("wu-relay", "relay", self.RELAY_CAPS, "idle", None)
                    self.stop.wait(2.0)
                    continue
                self._run_relay_job(job)
            except Exception as e:
                if job:
                    try:
                        db.job_complete(job["id"], "wu-relay", False, -1, "", "relay error: %s" % e)
                    except Exception:
                        pass
                self.stop.wait(2.0)

    def _run_relay_job(self, job):
        jid = job["id"]
        db.workers_upsert("wu-relay", "relay", self.RELAY_CAPS, "busy", jid)
        payload = job.get("payload") or {}
        script = payload.get("script") or ""
        timeout_s = int(payload.get("timeout_s") or 60)
        target = (job.get("target") or "any").lower()
        if target == "any":
            target = "pi"
        if actions.JOB_FORBIDDEN.search(script):
            db.job_complete(jid, "wu-relay", False, 126, "", "forbidden command rejected by relay (reboot/poweroff/fastboot/shutdown/wol_send)")
            db.workers_upsert("wu-relay", "relay", self.RELAY_CAPS, "idle", None)
            return
        hb_stop = threading.Event()

        def heartbeat():
            while not hb_stop.wait(20):
                try:
                    db.job_heartbeat(jid, "wu-relay", 60)
                except Exception:
                    pass

        th = threading.Thread(target=heartbeat, daemon=True)
        th.start()
        try:
            if target == "pi":
                b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
                cmd = config.PI_SSH + ["echo %s | base64 -d | sh" % b64]
                rc, out, err = self._sub(cmd, timeout_s)
            elif target == "phone":
                b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
                cmd = config.PHONE_SSH + ["echo %s | base64 -d | sh" % b64]
                rc, out, err = self._sub(cmd, timeout_s)
            elif target == "msi":
                enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
                cmd = config.MSI_SSH_CMD + ["powershell -NoProfile -EncodedCommand " + enc]
                rc, out, err = self._sub(cmd, timeout_s)
            elif target == "wu":
                if os.name == "nt":
                    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
                    cmd = ["powershell", "-NoProfile", "-Command", script]
                else:
                    cmd = ["sh", "-c", script]
                rc, out, err = self._sub(cmd, timeout_s)
            else:
                rc, out, err = 2, "", "unsupported relay target: %s" % target
            db.job_complete(jid, "wu-relay", rc == 0, rc, out, err, {"executed_on": target, "by": "wu-relay"})
        finally:
            hb_stop.set()
            db.workers_upsert("wu-relay", "relay", self.RELAY_CAPS, "idle", None)

    @staticmethod
    def _sub(cmd, timeout_s):
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=timeout_s, creationflags=NO_WINDOW)
            return r.returncode, (r.stdout or b"").decode("utf-8", errors="replace"), (r.stderr or b"").decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return 124, "", "timeout after %ss" % timeout_s
        except Exception as e:
            return 1, "", str(e)

    def start(self):
        threads = [
            ("wu", self.wu_loop, config.SAMPLE_INTERVAL_S),
            ("msi", self.msi_loop, config.REMOTE_INTERVAL_S),
            ("pi", self.pi_loop, config.REMOTE_INTERVAL_S),
            ("phone", self.phone_loop, 45),
            ("onecloud", self.onecloud_loop, 60),
            ("cloud", self.cloud_loop, config.CLOUD_SYNC_INTERVAL_S),
            ("relay", self.relay_loop, 2),
        ]
        for name, fn, interval in threads:
            threading.Thread(target=self._loop, args=(name, fn, interval), name="loop-" + name, daemon=True).start()
        threading.Thread(target=self._prune_loop, daemon=True).start()

    def _prune_loop(self):
        while not self.stop.is_set():
            try:
                db.prune_old()
            except Exception:
                pass
            self.stop.wait(3600)


runtime = Runtime()

# ---------------------------------------------------------------- state builder
def build_state():
    now = int(time.time())
    latest = db.latest_samples()
    ts_peers = (db.kv_get("tailscale", {}) or {}).get("peers", {})
    phone_cloud = db.kv_get("phone_cloud", {}) or {}
    cloud = db.kv_get("cloud_sync", {}) or {}
    consoles = (db.kv_get("consoles_health", {}) or {}).get("list") or []
    devices = []
    alerts = []
    for meta in config.DEVICES:
        did = meta["id"]
        s = latest.get(did) or {}
        ts = s.get("ts") or 0
        extra = s.get("extra") or {}
        age = now - ts if ts else 10 ** 9
        if did == "wu":
            online = age < 120
        elif did in ("msi", "pi", "onecloud", "pad8"):
            online = age < (180 if did == "onecloud" else 150)
        elif did == "phone":
            fresh_cloud = bool(phone_cloud.get("fetched")) and (now - phone_cloud["fetched"] < 600) and (now - (phone_cloud.get("src_ts") or 0) < 900)
            online = (age < 150) or fresh_cloud
            if fresh_cloud:
                extra = dict(extra)
                extra.setdefault("cloud_heartbeat_ts", (phone_cloud.get("data") or {}).get("ts"))
        elif did == "bhouse":
            online = bool(ts_peers.get("韩雪松的电脑"))
            if online and not extra:
                extra = {"source": "tailnet", "tcp22": "open", "note": "tailnet 在线；缺 SSH 凭据，指标待接入"}
        else:
            online = age < 180
        m = None
        if s:
            mem_pct = None
            mem_used = s.get("mem_used")
            mem_total = s.get("mem_total")
            if mem_used is not None and mem_total:
                mem_pct = round(100.0 * mem_used / mem_total, 1)
            m = {
                "cpu": s.get("cpu"), "mem_pct": mem_pct,
                "mem_used_mb": mem_used, "mem_total_mb": mem_total,
                "temp": s.get("temp"), "gpu": s.get("gpu"), "gpu_temp": s.get("gpu_temp"),
                "extra": extra,
            }
            if online:
                if m["cpu"] is not None and m["cpu"] >= 90:
                    alerts.append({"level": "warn", "device": did, "text": "%s CPU %s%%" % (meta["name"], m["cpu"])})
                if m["mem_pct"] is not None and m["mem_pct"] >= 85:
                    alerts.append({"level": "warn", "device": did, "text": "%s 内存 %s%%" % (meta["name"], m["mem_pct"])})
                if m["temp"] is not None and m["temp"] >= 75:
                    alerts.append({"level": "crit", "device": did, "text": "%s 温度 %s°C" % (meta["name"], m["temp"])})
                if m["gpu_temp"] is not None and m["gpu_temp"] >= 80:
                    alerts.append({"level": "warn", "device": did, "text": "%s GPU %s°C" % (meta["name"], m["gpu_temp"])})
        dev = {
            "id": did, "name": meta["name"], "subtitle": meta["subtitle"], "kind": meta["kind"],
            "icon": meta["icon"], "online": online, "last_seen": ts,
            "metrics": m, "capabilities": meta["capabilities"], "notes": meta["notes"],
            "actions": actions.actions_for_device(did),
        }
        if did == "phone" and phone_cloud:
            dev["cloud"] = phone_cloud.get("data")
        devices.append(dev)
    cpu_vals = [d["metrics"]["cpu"] for d in devices if d["online"] and d["metrics"] and d["metrics"]["cpu"] is not None]
    mem_vals = [d["metrics"]["mem_pct"] for d in devices if d["online"] and d["metrics"] and d["metrics"]["mem_pct"] is not None]
    if not cloud.get("ok") and cloud.get("detail"):
        alerts.append({"level": "warn", "device": "wu", "text": "云同步失败: %s" % str(cloud.get("detail"))[:60]})  # offpeak-20261217-T05: 移到 summary 前，保证计数一致
    summary = {
        "online": sum(1 for d in devices if d["online"]), "total": len(devices),
        "avg_cpu": round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else None,
        "avg_mem": round(sum(mem_vals) / len(mem_vals), 1) if mem_vals else None,
        "alerts": len(alerts),
    }
    return {
        "ts": now,
        "version": VERSION,
        "summary": summary,
        "devices": devices,
        "alerts": alerts,
        "consoles": consoles,
        "policy": {"wol": actions.wol_policy(), "write_enabled": config.WRITE_ENABLED},
        "cloud": cloud,
        "tasks": {"counts": db.job_counts(), "workers": db.workers_list()},
        "tailscale": {"ts": (db.kv_get("tailscale", {}) or {}).get("ts"), "peers": ts_peers},
        "audit": db.recent_audit(10),
        "host": {"name": "wuhost", "control_device": "Xiaomi 14"},
    }


# ---------------------------------------------------------------- FastAPI
ensure_tokens()
_token_cache = {}
for name, t in ensure_tokens().get("tokens", {}).items():
    _token_cache[t["sha256"]] = {"name": name, "scopes": t.get("scopes", [])}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
db.init_db()
runtime.start()


@app.get("/health")
def health():
    return {"ok": True, "service": "zongkongtai", "version": VERSION, "ts": int(time.time()), "write_enabled": config.WRITE_ENABLED}


@app.get("/api/v1/bootstrap")
def api_bootstrap(request: Request):
    """tailnet 免登录入口：仅在经受信 tailscale serve 反代访问时发放 admin token。"""
    if not tailnet_trusted(request):
        raise HTTPException(status_code=403, detail="tailnet identity required; use token login")
    try:
        tok = config.ADMIN_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        raise HTTPException(500, "admin token unavailable")
    return {"ok": True, "mode": "tailnet", "token": tok, "scopes": list(ALL_SCOPES)}


@app.get("/api/v1/whoami")
def api_whoami(request: Request):
    """调试：显示是否被判定为受信 tailnet 请求（不返回任何令牌）。"""
    return {
        "client": request.client.host if request.client else None,
        "host": request.headers.get("host"),
        "tailnet_trusted": tailnet_trusted(request),
        "tailscale_headers": {k: v for k, v in request.headers.items() if k.lower().startswith("tailscale") or k.lower() in ("host", "x-forwarded-for")},
    }


@app.get("/api/v1/state")
def api_state(_=Depends(require("read"))):
    return build_state()


@app.get("/api/v1/metrics")
def api_metrics(device: str = Query(...), window: str = Query("1h"), _=Depends(require("read"))):
    if device not in config.DEVICE_BY_ID:
        raise HTTPException(404, "unknown device")
    if window not in ("30m", "1h", "24h", "7d"):
        raise HTTPException(400, "bad window")
    return db.sample_history(device, window)


@app.get("/api/v1/metrics/export")
def api_export(since_ts: int = Query(0), limit: int = Query(5000), _=Depends(require("export"))):
    lim = max(0, min(int(limit), 20000))  # offpeak-20261217-T04: 负 limit 收 0，防绕过 2 万上限
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM samples WHERE ts > ? ORDER BY ts ASC LIMIT ?", (since_ts, lim)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["extra"] = json.loads(d.get("extra") or "{}")
        except Exception:
            d["extra"] = {}
        out.append(d)
    return {"samples": out, "count": len(out)}


@app.post("/api/v1/actions/{action_id}")
async def api_action(action_id: str, request: Request, _=Depends(require("control"))):
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "cross-site request rejected")
    act = actions.ACTION_BY_ID.get(action_id)
    if act and act.get("kind") in ("control", "danger") and not config.WRITE_ENABLED:
        raise HTTPException(403, "write disabled (read-only mode)")
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    if not isinstance(body, dict):
        raise HTTPException(400, "json object required")  # offpeak-20261217-T02（解析失败已成 {}，此处拦 list/str/null）
    res = actions.execute(
        action_id, runtime=runtime,
        actor=(_.get("name") if isinstance(_, dict) else "admin"),
        confirm=str(body.get("confirm") or ""), reason=str(body.get("reason") or ""),
        params=(body.get("params") if isinstance(body.get("params"), dict) else body),
    )
    return JSONResponse(res, status_code=200 if res.get("ok") else 200)


@app.get("/api/v1/perfhub/status")
def api_perfhub_status(_=Depends(require("read"))):
    st = perfhub_client.status(compact=False)
    if not st:
        raise HTTPException(503, "PerfHub unreachable")
    return st


@app.post("/api/v1/jobs")
async def api_job_submit(request: Request, user=Depends(require("job:submit"))):
    if not config.WRITE_ENABLED:
        raise HTTPException(403, "write disabled (read-only mode)")
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "json object required")  # offpeak-20261217-T02
    title = str(body.get("title") or "").strip()[:120]
    script = str(body.get("script") or "").strip()
    target = str(body.get("target") or "any").strip().lower()
    try:
        timeout_s = int(body.get("timeout_s") or 60)
    except (TypeError, ValueError):
        raise HTTPException(400, "invalid timeout_s")  # offpeak-20261217-T02
    if not title or not script:
        raise HTTPException(400, "title and script required")
    if len(script) > 20000:
        raise HTTPException(400, "script too long")
    if target not in ("any", "pi", "phone", "msi", "wu", "pad8"):
        raise HTTPException(400, "bad target")
    if actions.JOB_FORBIDDEN.search(script):
        raise HTTPException(400, "script contains forbidden command (reboot/poweroff/fastboot/shutdown/wol_send)")
    timeout_s = max(5, min(timeout_s, 600))
    idem = body.get("idempotency_key")
    if idem and db.job_get_by_idem(str(idem)):
        return {"job": db.job_get_by_idem(str(idem)), "duplicate": True}
    job_id = "job-" + time.strftime("%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    db.job_create(job_id, title, "shell", target, {"script": script, "timeout_s": timeout_s}, str(idem) if idem else None)
    return {"job": db.job_get(job_id)}


@app.get("/api/v1/jobs")
def api_jobs(limit: int = Query(50), _=Depends(require("read"))):
    return {"jobs": db.jobs_list(min(limit, 200)), "counts": db.job_counts(), "workers": db.workers_list()}


@app.get("/api/v1/jobs/{job_id}")
def api_job(job_id: str, _=Depends(require("read"))):
    j = db.job_get(job_id)
    if not j:
        raise HTTPException(404, "no such job")
    return j


@app.post("/api/v1/jobs/{job_id}/cancel")
def api_job_cancel(job_id: str, _=Depends(require("job:submit"))):
    db.job_cancel(job_id)
    return {"ok": True, "job": db.job_get(job_id)}


@app.post("/api/v1/worker/claim")
async def api_worker_claim(request: Request, _=Depends(require("job:work"))):
    if not config.WRITE_ENABLED:
        raise HTTPException(403, "write disabled (read-only mode)")
    body = await request.json()
    wid = str(body.get("worker_id") or "").strip()[:80]
    caps = body.get("caps") or []
    if not wid or not isinstance(caps, list):
        raise HTTPException(400, "worker_id and caps required")
    db.workers_upsert(wid, "node", caps, "polling", None)
    job = db.job_claim(wid, caps)
    if not job:
        return Response(status_code=204)
    db.workers_upsert(wid, "node", caps, "busy", job["id"])
    return {"task": {"id": job["id"], "title": job["title"], "target": job["target"],
                     "payload": job["payload"], "attempts": job["attempts"]}}


@app.post("/api/v1/worker/heartbeat")
async def api_worker_hb(request: Request, _=Depends(require("job:work"))):
    body = await request.json()
    wid = str(body.get("worker_id") or "")
    tid = str(body.get("task_id") or "")
    if wid and tid:
        db.job_heartbeat(tid, wid, 60)
    db.workers_upsert(wid, "node", body.get("caps") or [], "busy" if tid else "idle", tid or None)
    return {"ok": True}


@app.post("/api/v1/worker/complete")
async def api_worker_complete(request: Request, _=Depends(require("job:work"))):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "json object required")  # offpeak-20261217-T02
    wid = str(body.get("worker_id") or "")
    tid = str(body.get("task_id") or "")
    if not wid or not tid:
        raise HTTPException(400, "worker_id and task_id required")
    if body.get("exit_code") is not None:
        try:
            exit_code = int(body.get("exit_code"))
        except (TypeError, ValueError):
            raise HTTPException(400, "invalid exit_code")  # offpeak-20261217-T02
    else:
        exit_code = 0 if body.get("ok") else 1
    job = db.job_complete(tid, wid, bool(body.get("ok")), exit_code,
                          str(body.get("stdout") or ""), str(body.get("stderr") or ""), body.get("extra") or {})
    db.workers_upsert(wid, "node", body.get("caps") or [], "idle", None)
    return {"ok": True, "job": job}


@app.post("/api/v1/ingest")
async def api_ingest(request: Request, _=Depends(require("ingest"))):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "json object required")  # offpeak-20261217-T02
    did = str(body.get("device") or "").strip()[:40]
    if not did:
        raise HTTPException(400, "device required")
    try:
        ts = int(body.get("ts") or time.time())
    except (TypeError, ValueError):
        raise HTTPException(400, "invalid ts")  # offpeak-20261217-T02
    m = body.get("metrics") or body
    if not isinstance(m, dict):
        raise HTTPException(400, "invalid metrics")  # offpeak-20261217-T02
    data = {
        "cpu": m.get("cpu"), "mem_used_mb": m.get("mem_used_mb"), "mem_total_mb": m.get("mem_total_mb"),
        "temp": m.get("temp"), "gpu": m.get("gpu"), "gpu_temp": m.get("gpu_temp"),
        "extra": m.get("extra") or {}, "meta": m.get("meta") or {},
    }
    db.insert_sample(did, ts, data)
    return {"ok": True, "device": did, "ts": ts}


@app.get("/api/v1/audit")
def api_audit(limit: int = Query(30), _=Depends(require("read"))):
    return {"audit": db.recent_audit(min(limit, 200))}


@app.post("/api/v1/cloud/sync")
def api_cloud_sync(_=Depends(require("control"))):
    return runtime.cloud_sync_now()


# ---------------------------------------------------------------- static / PWA
app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.get("/")
def index():
    f = config.STATIC_DIR / "index.html"
    if not f.exists():
        return JSONResponse({"ok": False, "detail": "frontend not built yet"}, status_code=503)
    return FileResponse(str(f), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    f = config.STATIC_DIR / "manifest.webmanifest"
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(str(f), media_type="application/manifest+json")


@app.get("/sw.js")
def sw():
    f = config.STATIC_DIR / "sw.js"
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(str(f), media_type="application/javascript", headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    print("[zongkongtai] starting on %s:%s  admin_token=%s" % (config.HOST, config.PORT, config.ADMIN_TOKEN_FILE))
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")
