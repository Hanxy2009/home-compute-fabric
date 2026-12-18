# -*- coding: utf-8 -*-
"""WU 本机采集：psutil（CPU/内存/磁盘）+ PowerShell（ACPI 温度 / 核显 GPU 占用）。"""
import json
import subprocess
import time

import psutil

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_PS = r"""
$o = @{}
try {
  $t = Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop | Select-Object -First 1
  if ($t) { $o.temp = [math]::Round($t.CurrentTemperature/10 - 273.15, 1) }
} catch {}
try {
  if (-not $o.ContainsKey('temp')) {
    $s = Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation -ErrorAction Stop | Select-Object -First 1
    if ($s -and $s.HighPrecisionTemperature) { $o.temp = [math]::Round($s.HighPrecisionTemperature/10 - 273.15, 1) }
  }
} catch {}
try {
  $c = Get-Counter '\GPU Engine(*)\Utilization Percentage' -SampleInterval 1 -MaxSamples 1 -ErrorAction Stop
  $mx = ($c.CounterSamples | Where-Object { $null -ne $_.CookedValue } | Measure-Object -Property CookedValue -Maximum).Maximum
  if ($null -ne $mx) { $o.gpu = [math]::Round([math]::Min(100, [double]$mx), 1) }
} catch {}
$o | ConvertTo-Json -Compress
"""

_cache = {"ts": 0, "data": {}}
_CACHE_TTL = 15


def _ps_metrics():
    now = time.time()
    if now - _cache["ts"] < _CACHE_TTL:
        return _cache["data"]
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", _PS],
            capture_output=True, timeout=12, creationflags=NO_WINDOW,
        )
        txt = (r.stdout or b"").decode("utf-8", errors="replace").strip()
        lines = [l for l in txt.splitlines() if l.strip().startswith("{")]
        data = json.loads(lines[-1]) if lines else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    _cache["ts"], _cache["data"] = now, data
    return data


def collect():
    cpu = psutil.cpu_percent(interval=0.25)
    vm = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage("C:\\")
        disk_free_gb = round(disk.free / (1024 ** 3), 1)
        disk_pct = round(disk.percent, 1)
    except Exception:
        disk_free_gb, disk_pct = None, None
    aux = _ps_metrics()
    temp = aux.get("temp")
    try:
        temp = round(float(temp), 1) if temp is not None else None
        if temp is not None and not (-20 <= temp <= 120):
            temp = None
    except (TypeError, ValueError):
        temp = None
    gpu = aux.get("gpu")
    try:
        gpu = round(float(gpu), 1) if gpu is not None else None
    except (TypeError, ValueError):
        gpu = None
    try:
        load = [round(x, 2) for x in psutil.getloadavg()]
    except Exception:
        load = None
    extra = {
        "disk_free_gb": disk_free_gb, "disk_pct": disk_pct, "load": load,
        "temp_src": ("acpi" if temp is not None else None),
        "gpu_src": ("igpu_counter" if gpu is not None else None),
        "boot_ts": int(psutil.boot_time()),
    }
    return {
        "cpu": round(cpu, 1),
        "mem_used_mb": round((vm.total - vm.available) / (1024 ** 2)),
        "mem_total_mb": round(vm.total / (1024 ** 2)),
        "temp": temp, "gpu": gpu, "gpu_temp": None, "extra": extra,
        "meta": {"cpu": "i3-9100T", "mem_gb": 8},
    }


if __name__ == "__main__":
    print(json.dumps(collect(), ensure_ascii=False))
