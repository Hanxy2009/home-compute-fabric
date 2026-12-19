# -*- coding: utf-8 -*-
"""远程设备采集：MSI（SSH+EncodedCommand）、<pi-node>（SSH /proc）、<phone>（SSH 8022）、
玩客云（filehub HTTP）、Tailscale 节点在线表。全部带超时，失败返回 None 不抛异常。"""
import base64
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request

import config

_state = {"cpu_prev": {}}
_tailscale_cache = {"ts": 0, "data": {}}


def _run(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = (r.stdout or b"").decode("utf-8", errors="replace")
        err = (r.stderr or b"").decode("utf-8", errors="replace")
        return r.returncode, out, err
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:
        return 1, "", str(e)


def _cpu_from_stat(device, line):
    """根据 /proc/stat 首行与上次样本计算 CPU%。"""
    parts = line.split()
    if not parts or parts[0] != "cpu":
        return None
    try:
        nums = [int(x) for x in parts[1:9]]
    except ValueError:
        return None
    total = sum(nums)
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
    prev = _state["cpu_prev"].get(device)
    _state["cpu_prev"][device] = (total, idle)
    if not prev:
        return None
    dt, di = total - prev[0], idle - prev[1]
    if dt <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (1.0 - di / dt))), 1)


# ------------------------------------------------------------------ MSI
_MSI_PS = r"""
$ErrorActionPreference='SilentlyContinue'
$cpu=(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average
$os=Get-CimInstance Win32_OperatingSystem
$gpu=(nvidia-smi --query-gpu=temperature.gpu,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits | Select-Object -First 1)
$d=Get-PSDrive C
$o=@{cpu=[math]::Round($cpu,1); mem_total_mb=[math]::Round($os.TotalVisibleMemorySize/1024); mem_used_mb=[math]::Round(($os.TotalVisibleMemorySize-$os.FreePhysicalMemory)/1024); gpu="$gpu"; disk_free_gb=[math]::Round($d.Free/1GB,1)}
$o | ConvertTo-Json -Compress
"""


def collect_msi():
    enc = base64.b64encode(_MSI_PS.encode("utf-16-le")).decode("ascii")
    rc, out, err = _run(config.MSI_SSH_CMD + ["powershell -NoProfile -EncodedCommand " + enc], timeout=25)
    if rc != 0:
        return None
    line = ""
    for l in out.splitlines():
        if l.strip().startswith("{"):
            line = l.strip()
    if not line:
        return None
    try:
        d = json.loads(line)
    except Exception:
        return None
    gpu = str(d.get("gpu") or "")
    g = [x.strip() for x in gpu.split(",")]
    gpu_temp = gpu_util = gpu_mem_used = gpu_mem_total = None
    if len(g) >= 4:
        try:
            gpu_temp = round(float(g[0]), 1)
            gpu_util = round(float(g[1]), 1)
            gpu_mem_used = int(float(g[2]))
            gpu_mem_total = int(float(g[3]))
        except ValueError:
            pass
    return {
        "cpu": d.get("cpu"),
        "mem_used_mb": d.get("mem_used_mb"), "mem_total_mb": d.get("mem_total_mb"),
        "temp": None, "gpu": gpu_util, "gpu_temp": gpu_temp, "gpu_mem_used_mb": gpu_mem_used,
        "gpu_mem_total_mb": gpu_mem_total,
        "extra": {
            "disk_free_gb": d.get("disk_free_gb"),
            "gpu_mem_used_mb": gpu_mem_used, "gpu_mem_total_mb": gpu_mem_total,
            "gpu_src": ("nvidia-smi" if gpu_util is not None else None),
        },
        "meta": {"cpu": "MSI desktop", "gpu": "NVIDIA"},
    }


# ------------------------------------------------------------------ <pi-node>
_PI_CMD = (
    "echo LOAD $(cut -d' ' -f1 /proc/loadavg); "
    "grep -E '^(MemTotal|MemAvailable):' /proc/meminfo; "
    "echo TZ0 $(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null); "
    "echo DF $(df -Pm / | tail -1); "
    "head -1 /proc/stat; "
    "echo UP $(cut -d' ' -f1 /proc/uptime)"
)


def collect_pi():
    rc, out, err = _run(config.PI_SSH + [_PI_CMD], timeout=15)
    if rc != 0:
        return None
    vals = {}
    stat_line = ""
    for l in out.splitlines():
        if l.startswith("cpu "):
            stat_line = l
        elif l.startswith("LOAD "):
            vals["load"] = l.split(" ", 1)[1].strip()
        elif l.startswith("MemTotal:"):
            vals["mem_total_kb"] = int(l.split()[1])
        elif l.startswith("MemAvailable:"):
            vals["mem_avail_kb"] = int(l.split()[1])
        elif l.startswith("TZ0 "):
            vals["tz"] = l.split(" ", 1)[1].strip()
        elif l.startswith("DF "):
            parts = l.split()
            if len(parts) >= 6:
                vals["disk_free_mb"] = int(parts[4])
                vals["disk_total_mb"] = int(parts[2])
        elif l.startswith("UP "):
            vals["uptime_s"] = float(l.split(" ", 1)[1].strip() or 0)
    cpu = _cpu_from_stat("pi", stat_line) if stat_line else None
    if "mem_total_kb" not in vals:
        return None
    mem_total = vals["mem_total_kb"] // 1024
    mem_avail = vals.get("mem_avail_kb", vals["mem_total_kb"]) // 1024
    temp = None
    try:
        t = float(vals.get("tz") or 0)
        if t > 0:
            temp = round(t / 1000.0, 1)
    except ValueError:
        pass
    return {
        "cpu": cpu,
        "mem_used_mb": mem_total - mem_avail, "mem_total_mb": mem_total,
        "temp": temp, "gpu": None, "gpu_temp": None,
        "extra": {
            "load": vals.get("load"), "disk_free_gb": round(vals.get("disk_free_mb", 0) / 1024.0, 1),
            "disk_total_gb": round(vals.get("disk_total_mb", 0) / 1024.0, 1),
            "uptime_s": int(vals.get("uptime_s", 0)),
            "temp_src": ("thermal_zone0" if temp is not None else None),
        },
        "meta": {"cpu": "Pi 4B", "mem_gb": 2},
    }


# ------------------------------------------------------------------ <phone>
_Phone_CMD = (
    "head -1 /proc/stat; "
    "grep -E '^(MemTotal|MemAvailable):' /proc/meminfo; "
    "echo LOAD $(cat /proc/loadavg); "
    "echo BTEMP $(cat /sys/class/power_supply/battery/temp 2>/dev/null); "
    "echo BCAP $(cat /sys/class/power_supply/battery/capacity 2>/dev/null); "
    "echo BSTAT $(cat /sys/class/power_supply/battery/status 2>/dev/null); "
    "for z in /sys/class/thermal/thermal_zone*; do echo TZ $(cat $z/type 2>/dev/null) $(cat $z/temp 2>/dev/null); done; "
    "echo UP $(cut -d' ' -f1 /proc/uptime)"
)


def collect_phone():
    rc, out, err = _run(config.PHONE_SSH + [_Phone_CMD], timeout=18)
    if rc != 0:
        return None
    vals = {"tz": []}
    stat_line = ""
    for l in out.splitlines():
        l = l.strip()
        if l.startswith("cpu "):
            stat_line = l
        elif l.startswith("LOAD "):
            vals["load"] = l.split(" ", 1)[1].strip()
        elif l.startswith("MemTotal:"):
            vals["mem_total_kb"] = int(l.split()[1])
        elif l.startswith("MemAvailable:"):
            vals["mem_avail_kb"] = int(l.split()[1])
        elif l.startswith("BTEMP "):
            vals["btemp"] = l.split(" ", 1)[1].strip()
        elif l.startswith("BCAP "):
            vals["bcap"] = l.split(" ", 1)[1].strip()
        elif l.startswith("BSTAT "):
            vals["bstat"] = l.split(" ", 1)[1].strip()
        elif l.startswith("TZ "):
            parts = l.split()
            if len(parts) >= 3:
                vals["tz"].append((parts[1], parts[2]))
        elif l.startswith("UP "):
            vals["uptime_s"] = float(l.split(" ", 1)[1].strip() or 0)
    if "mem_total_kb" not in vals:
        return None
    cpu = _cpu_from_stat("phone", stat_line) if stat_line else None
    mem_total = vals["mem_total_kb"] // 1024
    mem_avail = vals.get("mem_avail_kb", vals["mem_total_kb"]) // 1024
    # 温度：优先 thermal_zone 中合理值（>1000 为毫摄氏度），否则电池温度（0.1℃）
    temp = None
    for name, raw in vals["tz"]:
        try:
            t = float(raw)
        except ValueError:
            continue
        if t > 1000:
            t = t / 1000.0
        elif t > 120 and t <= 1000:
            continue
        if 0 < t < 120:
            temp = round(t, 1)
            break
    btemp = None
    try:
        bt = float(vals.get("btemp") or 0)
        if bt > 0:
            btemp = round(bt / 10.0, 1)
    except ValueError:
        pass
    if temp is None:
        temp = btemp
    bc = None
    try:
        bc = int(float(vals.get("bcap") or 0))
    except ValueError:
        pass
    return {
        "cpu": cpu,
        "mem_used_mb": mem_total - mem_avail, "mem_total_mb": mem_total,
        "temp": temp, "gpu": None, "gpu_temp": None,
        "extra": {
            "load": vals.get("load"), "battery_pct": bc, "battery_status": (vals.get("bstat") or "").strip(),
            "battery_temp": btemp, "uptime_s": int(vals.get("uptime_s", 0)),
            "temp_src": ("thermal_zone" if temp is not None and vals.get("tz") else "battery"),
        },
        "meta": {"cpu": "Snapdragon 870", "mem_gb": 8},
    }


# ------------------------------------------------------------------ 玩客云 / <phone> 云端心跳
def _http_get(url, timeout=5):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "zongkongtai/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", errors="replace")
    except Exception:
        return 0, ""


def collect_onecloud():
    st, body = _http_get(config.ONECLOUD_BASE + "/api/devices", timeout=5)
    if st != 200:
        return None
    try:
        d = json.loads(body)
        n_dev = len(d.get("devices", []))
        last = d.get("devices", [{}])[0].get("last_seen") if d.get("devices") else None
    except Exception:
        n_dev, last = None, None
    gst, _ = _http_get("http://<lan-ip>:9091/", timeout=4)
    return {
        "cpu": None, "mem_used_mb": None, "mem_total_mb": None,
        "temp": None, "gpu": None, "gpu_temp": None,
        "extra": {
            "gateway_ok": gst == 200, "gateway_http": gst,
            "filehub_devices": n_dev, "last_upload": last,
            "note": "无 SSH 通道（仅 HTTP 探测/filehub API）；CPU/内存指标待接入 node_agent",
        },
        "meta": {"cpu": "Amlogic S805", "role": "cloud archive"},
    }


def phone_cloud_health():
    st, body = _http_get(config.ONECLOUD_BASE + "/dl?path=/devices/phone/status.json", timeout=5)
    if st != 200 or not body.strip().startswith("{"):
        return None
    try:
        return json.loads(body)
    except Exception:
        return None


# ------------------------------------------------------------------ Tailscale
def tailscale_peers(force=False):
    now = time.time()
    if not force and now - _tailscale_cache["ts"] < config.TAILSCALE_INTERVAL_S:
        return _tailscale_cache["data"]
    data = {}
    try:
        r = subprocess.run([config.TAILSCALE_EXE, "status", "--json"], capture_output=True, timeout=10)
        j = json.loads((r.stdout or b"{}").decode("utf-8", errors="replace"))
        for _, v in (j.get("Peer") or {}).items():
            hn = v.get("HostName") or ""
            if "funnel" in hn:
                continue
            data[hn] = bool(v.get("Online"))
    except Exception:
        pass
    _tailscale_cache["ts"], _tailscale_cache["data"] = now, data
    return data


def peer_online(names):
    peers = tailscale_peers()
    for n in names:
        if peers.get(n):
            return True
    return False
