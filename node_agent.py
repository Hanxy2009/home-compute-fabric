#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""node_agent.py -- 总控台通用节点代理（纯 stdlib，Linux / Android Termux / <pad> proot 可用）。

用法：
  python3 node_agent.py --hub https://wu-<pi-node>.<tailnet>.ts.net:10003 --token <worker-token> \
      --device pad8 --caps pad8,linux,compute

功能：
  1) 每 interval 秒采集 /proc/stat、/proc/meminfo、/sys/class/thermal、磁盘、负载，
     POST {hub}/api/v1/ingest 上报（离线自动缓存内存队列，恢复补传）。
  2) 作为 worker 轮询 POST {hub}/api/v1/worker/claim 领任务，执行 shell，回报结果。
     领不到（HTTP 204）就等 interval 秒。
红线：本代理在任何情况下不执行 reboot/poweroff/fastboot 类命令（任务侧硬拒）。
"""
import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

FORBIDDEN = re.compile(r"\b(reboot|poweroff|shutdown|fastboot)\b")
_stop = False


def _on_sig(signum, frame):
    global _stop
    _stop = True


signal.signal(signal.SIGTERM, _on_sig)
signal.signal(signal.SIGINT, _on_sig)


def http_json(url, token, method="GET", body=None, timeout=12, expect_204=False):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
        "User-Agent": "zongkongtai-node-agent/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status == 204:
                return 204, None
            raw = r.read().decode("utf-8", errors="replace")
            try:
                return r.status, json.loads(raw)
            except Exception:
                return r.status, raw
    except urllib.error.HTTPError as e:
        if expect_204 and e.code == 204:
            return 204, None
        try:
            return e.code, json.loads(e.read().decode("utf-8", errors="replace"))
        except Exception:
            return e.code, None
    except Exception as e:
        return 0, {"error": str(e)}


# ---------------------------------------------------------------- metrics
_prev_cpu = {"total": 0, "idle": 0}


def _cpu_pct():
    try:
        with open("/proc/stat", "r") as f:
            line = f.readline()
        nums = [int(x) for x in line.split()[1:9]]
        total = sum(nums)
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        pt, pi = _prev_cpu["total"], _prev_cpu["idle"]
        _prev_cpu["total"], _prev_cpu["idle"] = total, idle
        if pt and total > pt:
            return round(max(0.0, min(100.0, 100.0 * (1.0 - (idle - pi) / (total - pt)))), 1)
    except Exception:
        pass
    return None


def _mem():
    try:
        info = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.strip().split()[0])
        total = info.get("MemTotal", 0) // 1024
        avail = info.get("MemAvailable", info.get("MemFree", 0)) // 1024
        return total - avail, total
    except Exception:
        return None, None


def _temp():
    cands = []
    try:
        for z in os.listdir("/sys/class/thermal"):
            if not z.startswith("thermal_zone"):
                continue
            base = "/sys/class/thermal/" + z
            try:
                raw = open(base + "/temp").read().strip()
                t = float(raw)
                if t > 1000:
                    t /= 1000.0
                if 0 < t < 120:
                    cands.append(t)
            except Exception:
                pass
    except Exception:
        pass
    if not cands:
        try:
            for h in os.listdir("/sys/class/hwmon"):
                base = "/sys/class/hwmon/" + h
                for f in os.listdir(base):
                    if f.startswith("temp") and f.endswith("_input"):
                        t = float(open(base + "/" + f).read().strip())
                        if t > 1000:
                            t /= 1000.0
                        if 0 < t < 120:
                            cands.append(t)
        except Exception:
            pass
    if not cands:
        return None
    # 取中位偏上：最高温度通常最能代表负载热点
    return round(max(cands), 1)


def collect_metrics():
    used, total = _mem()
    try:
        du = shutil.disk_usage("/")
        disk_free_gb = round(du.free / (1024 ** 3), 1)
        disk_pct = round(100.0 * du.used / du.total, 1) if du.total else None
    except Exception:
        disk_free_gb, disk_pct = None, None
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        load = None
    try:
        uptime_s = int(float(open("/proc/uptime").read().split()[0]))
    except Exception:
        uptime_s = None
    return {
        "cpu": _cpu_pct(), "mem_used_mb": used, "mem_total_mb": total,
        "temp": _temp(), "gpu": None, "gpu_temp": None,
        "extra": {"disk_free_gb": disk_free_gb, "disk_pct": disk_pct, "load": load,
                  "uptime_s": uptime_s, "source": "node_agent", "hostname": socket.gethostname()},
    }


# ---------------------------------------------------------------- jobs
def run_job(task, hub, token, worker_id, caps, device):
    tid = task["id"]
    payload = task.get("payload") or {}
    script = str(payload.get("script") or "")
    timeout_s = int(payload.get("timeout_s") or 60)
    if FORBIDDEN.search(script):
        http_json(hub + "/api/v1/worker/complete", token, "POST", {
            "worker_id": worker_id, "task_id": tid, "ok": False, "exit_code": 126,
            "stdout": "", "stderr": "forbidden command (reboot/poweroff/fastboot/shutdown) rejected by node_agent",
            "caps": caps, "extra": {"executed_on": device},
        })
        return
    hb_stop = threading.Event()

    def hb():
        while not hb_stop.wait(20):
            http_json(hub + "/api/v1/worker/heartbeat", token, "POST",
                      {"worker_id": worker_id, "task_id": tid, "caps": caps})

    threading.Thread(target=hb, daemon=True).start()
    try:
        r = subprocess.run(["sh", "-c", script], capture_output=True, timeout=timeout_s)
        out = (r.stdout or b"").decode("utf-8", errors="replace")
        err = (r.stderr or b"").decode("utf-8", errors="replace")
        rc = r.returncode
    except subprocess.TimeoutExpired:
        out, err, rc = "", "timeout after %ss" % timeout_s, 124
    except Exception as e:
        out, err, rc = "", str(e), 1
    finally:
        hb_stop.set()
    http_json(hub + "/api/v1/worker/complete", token, "POST", {
        "worker_id": worker_id, "task_id": tid, "ok": rc == 0, "exit_code": rc,
        "stdout": out[-4000:], "stderr": err[-2000:], "caps": caps,
        "extra": {"executed_on": device},
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", required=True, help="如 https://wu-<pi-node>.<tailnet>.ts.net:10003")
    ap.add_argument("--token", required=True, help="worker token")
    ap.add_argument("--device", default=socket.gethostname(), help="device id，如 pad8 / pad8pro / pi")
    ap.add_argument("--caps", default="", help="逗号分隔能力/目标名，如 pad8,linux,compute")
    ap.add_argument("--worker-id", default="", help="默认 <device>-agent")
    ap.add_argument("--interval", type=int, default=20)
    ap.add_argument("--no-jobs", action="store_true")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    hub = args.hub.rstrip("/")
    device = args.device
    worker_id = args.worker_id or (device + "-agent")
    caps = [c.strip() for c in args.caps.split(",") if c.strip()] or [device, "compute"]
    pending = []  # 离线缓冲
    print("[node_agent] device=%s worker=%s caps=%s hub=%s" % (device, worker_id, caps, hub), flush=True)
    while not _stop:
        t0 = time.time()
        # 1) metrics
        m = collect_metrics()
        body = {"device": device, "ts": int(time.time()), "metrics": m}
        st, _ = http_json(hub + "/api/v1/ingest", args.token, "POST", body)
        if st != 200:
            pending.append(body)
            pending = pending[-500:]
        else:
            if pending:
                keep = []
                for p in pending:
                    s2, _ = http_json(hub + "/api/v1/ingest", args.token, "POST", p)
                    if s2 != 200:
                        keep.append(p)
                pending = keep
        # 2) job
        if not args.no_jobs:
            st, d = http_json(hub + "/api/v1/worker/claim", args.token, "POST",
                              {"worker_id": worker_id, "caps": caps}, expect_204=True)
            if st == 200 and isinstance(d, dict) and d.get("task"):
                t = d["task"]
                print("[node_agent] claim %s %s" % (t.get("id"), t.get("title")), flush=True)
                run_job(t, hub, args.token, worker_id, caps, device)
        if args.once:
            break
        dur = time.time() - t0
        while not _stop and time.time() - t0 < args.interval:
            time.sleep(min(1.0, max(0.05, args.interval - dur)))
    print("[node_agent] stopped", flush=True)


if __name__ == "__main__":
    main()
