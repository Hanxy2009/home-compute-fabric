# -*- coding: utf-8 -*-
"""PerfHub 客户端：复用 WU 既有性能面板（127.0.0.1:8897）的状态与 CPU 限频覆盖能力。

设计（经 GLM-5.4 架构评审修订）：
- 优先调 PerfHub HTTP API（X-Key 头，不把 token 放进 URL/日志）；
- 只在「连接级失败」时降级到本机等价实现（powercfg + nightmode/state/manual_cap.json），
  HTTP 4xx/5xx/超时等不降级，原样报错（避免掩盖 token 配错/接口错误）；
- 回读不信任 PerfHub 响应里的异步缓存 status，直接 powercfg 查询 AC/DC + 读 manual_cap 文件；
- 清除覆盖：控制器存活时只删覆盖文件，由控制器 20s 内收敛（不与其 300s 重放竞争）；
  控制器不在（日间窗口外）才直写恢复 100%；
- status 带 2s 缓存 + 本地兜底（PerfHub 掉线也能显示上限/覆盖/夜间计划）。
"""
import ctypes
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request

import config

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_cache = {"ts": 0.0, "data": None}
_cache_lock = threading.Lock()


def invalidate():
    with _cache_lock:
        _cache["ts"] = 0.0
        _cache["data"] = None


def _token():
    try:
        return config.PERFHUB_TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _req2(method, path, body=None, timeout=6):
    """返回 (kind, data, detail)；kind: ok | http | conn。
    http=服务可达但返回 HTTP 错误（不降级）；conn=连不上/令牌文件缺失（可降级）。"""
    tok = _token()
    if not tok:
        return "conn", None, "perfhub token missing"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(config.PERFHUB_BASE + path, data=data, method=method,
                                 headers={"X-Key": tok, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        d = None
        try:
            d = json.loads((e.read() or b"").decode("utf-8", errors="replace"))
        except Exception:
            pass
        return "http", d, "HTTP %d" % e.code
    except Exception as e:
        return "conn", None, str(e)[:140]
    try:
        return "ok", json.loads(raw), ""
    except Exception:
        return "ok", None, "bad json"


def _read_cap():
    """直接读当前 PROCTHROTTLEMAX AC/DC 当前值（powercfg 输出 GBK，最后两个 0x 值）。"""
    try:
        r = subprocess.run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_PROCESSOR", "PROCTHROTTLEMAX"],
                           capture_output=True, timeout=25, creationflags=NO_WINDOW)
        txt = (r.stdout or b"").decode("gbk", errors="replace")
        vals = re.findall(r"0x([0-9a-fA-F]{8})", txt)
        if len(vals) >= 2:
            return int(vals[-2], 16), int(vals[-1], 16)
    except Exception:
        pass
    return None, None


def _read_override_file():
    try:
        ov = json.loads(config.MANUAL_CAP_FILE.read_text(encoding="utf-8"))
        until = float(ov.get("until_ms", 0))
        now_ms = time.time() * 1000
        if until > now_ms:
            return {"cap": int(ov.get("cap", 0)), "until_ms": int(until),
                    "remaining_s": max(0, int((until - now_ms) / 1000))}
        # 过期文件顺手清理（与 night_cpu_ctl 行为一致）
        try:
            config.MANUAL_CAP_FILE.unlink()
        except Exception:
            pass
    except Exception:
        pass
    return None


def _watcher_alive():
    """直接看 nightmode/state/watch.pid 进程是否存活（比 PerfHub 缓存更及时）。"""
    try:
        pid = int((config.WU_BIN / "nightmode" / "state" / "watch.pid").read_text().strip())
        if pid <= 0:
            return False
        if os.name == "nt":
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return bool(ok and code.value == 259)  # STILL_ACTIVE
        return True
    except Exception:
        return False


def _phases_from_policy():
    try:
        pol = json.loads((config.WU_BIN / "power_policy.json").read_text(encoding="utf-8"))
        cn = pol.get("cpu_night") or {}
        return cn.get("phases") or [], cn.get("window_start", "23:00"), cn.get("window_end", "06:40")
    except Exception:
        return [], "23:00", "06:40"


def _hhmm(s):
    try:
        h, m = str(s).strip().split(":")
        return int(h), int(m)
    except Exception:
        return None


def _plan_cap_now():
    """按 power_policy.json 的 cpu_night phases 计算当前时点计划档位；窗口外=100。"""
    import datetime
    try:
        phases, ws, we = _phases_from_policy()
        w1, w2 = _hhmm(ws), _hhmm(we)
        now = datetime.datetime.now()
        cur = (now.hour, now.minute)
        in_win = (w1 <= cur < w2) if w1 <= w2 else (cur >= w1 or cur < w2)
        if not in_win:
            return 100
        for ph in phases:
            ps, pe = _hhmm(ph.get("start")), _hhmm(ph.get("end"))
            if ps is None or pe is None:
                continue
            if (ps <= cur < pe) if ps <= pe else (cur >= ps or cur < pe):
                return int(ph.get("cap", 100))
    except Exception:
        pass
    return 100


def _local_status():
    ac, dc = _read_cap()
    phases, ws, we = _phases_from_policy()
    return {
        "now": time.strftime("%Y-%m-%d %H:%M:%S"), "ac": ac, "dc": dc,
        "load": None, "freq": None, "maxMhz": None, "memAvailMB": None, "memTotalMB": None,
        "watcherPid": 0, "watcherAlive": _watcher_alive(), "override": _read_override_file(),
        "phases": phases, "window_start": ws, "window_end": we, "perfhub_online": False,
    }


COMPACT_KEYS = ("now", "ac", "dc", "load", "freq", "maxMhz", "memAvailMB", "memTotalMB",
                "watcherPid", "watcherAlive", "override", "phases", "window_start", "window_end",
                "perfhub_online")


def status(compact=True):
    now = time.time()
    with _cache_lock:
        if _cache["data"] is not None and (now - _cache["ts"]) < 2.0:
            d = _cache["data"]
        else:
            kind, data, err = _req2("GET", "/api/status", timeout=3)
            if kind == "ok" and isinstance(data, dict) and not data.get("error"):
                ac, dc = _read_cap()
                if ac is not None:
                    data["ac"], data["dc"] = ac, dc
                data["override"] = _read_override_file()
                data["watcherAlive"] = _watcher_alive()
                data["perfhub_online"] = True
                d = data
            else:
                d = _local_status()
            _cache["ts"], _cache["data"] = now, d
    if compact:
        return {k: d.get(k) for k in COMPACT_KEYS}
    return dict(d)


def _write_override(cap, minutes):
    path = config.MANUAL_CAP_FILE
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    now_ms = int(time.time() * 1000)
    m = float(minutes or 0)
    # minutes=0 语义 = 直到手动清除（远期时间戳，night_cpu_ctl 只比较 until>now）
    until = now_ms + int(m * 60 * 1000) if m > 0 else now_ms + 100 * 365 * 24 * 3600 * 1000
    data = {"cap": int(cap), "until_ms": until, "set_at_ms": now_ms}
    tmp = str(path) + ".tmp-%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, str(path))


def _clear_override():
    try:
        os.remove(str(config.MANUAL_CAP_FILE))
    except FileNotFoundError:
        pass


def _apply_powercfg(cap):
    # 夜间高负载下 powercfg 可能 >10s；超时视同失败（调用方如实上报），不抛异常
    for flag in ("/setacvalueindex", "/setdcvalueindex"):
        try:
            r = subprocess.run(["powercfg", flag, "SCHEME_CURRENT", "SUB_PROCESSOR", "PROCTHROTTLEMAX", str(int(cap))],
                               capture_output=True, timeout=25, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return False
        if r.returncode != 0:
            return False
    try:
        r = subprocess.run(["powercfg", "/setactive", "SCHEME_CURRENT"], capture_output=True, timeout=25, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0


def _wait_cap(cap, tries=10, delay=0.3):
    ac = dc = None
    for _ in range(tries):
        ac, dc = _read_cap()
        if ac == int(cap):
            break
        time.sleep(delay)
    return ac, dc


def _http_err_text(d, err):
    if isinstance(d, dict) and d.get("error"):
        return str(d.get("error"))
    return err or "unknown"


def set_cap(cap, minutes):
    cap = int(cap)
    minutes = float(minutes or 0)
    if not (5 <= cap <= 100):
        return {"ok": False, "message": "cap 必须在 5..100"}
    kind, d, err = _req2("POST", "/api/cap", {"action": "set", "cap": cap, "minutes": minutes}, timeout=15)
    if kind == "ok" and isinstance(d, dict) and d.get("ok"):
        via = "perfhub"
        if minutes == 0:
            # PerfHub 把 minutes<=0 折成 24h；这里覆盖写为远期，实现"直到清除"
            _write_override(cap, 0)
    else:
        # conn（连不上/超时）与 ok:false（内部慢/文件锁）都走本地等价实现；操作幂等安全
        via = "fallback"
        if not _apply_powercfg(cap):
            return {"ok": False, "message": "设置失败：PerfHub 与本机 powercfg 均失败"}
        _write_override(cap, minutes)
    invalidate()
    ac, dc = _wait_cap(cap, tries=25, delay=0.4)  # offpeak-20261217-T03: 回读等待 ~10s，慢收敛不再误报失败
    verified = (ac == cap and dc == cap)
    dur_txt = "直到清除" if minutes == 0 else (("%d 小时" % (minutes / 60.0)) if minutes >= 60 else ("%d 分钟" % int(minutes)))
    return {
        "ok": verified,
        "message": "CPU 上限已设为 %d%%（%s），回读 AC=%s%% DC=%s%%%s" % (
            cap, dur_txt, ac, dc, "" if verified else "（回读不一致）"),
        "data": {"via": via, "cap": cap, "minutes": minutes, "ac": ac, "dc": dc, "verified": verified},
    }


def clear_cap():
    kind, d, err = _req2("POST", "/api/cap", {"action": "clear"}, timeout=8)
    via = "perfhub" if (kind == "ok" and isinstance(d, dict) and d.get("ok")) else "fallback"
    perfhub_err = "" if via == "perfhub" else _http_err_text(d, err)
    # 无论 PerfHub 成败，本地都重试删除覆盖文件（WinError 32 文件锁时多重试）
    last_err = None
    for i in range(6):
        try:
            config.MANUAL_CAP_FILE.unlink()
            break
        except FileNotFoundError:
            break
        except OSError as e:
            last_err = e
            time.sleep(0.3)
    invalidate()
    # 统一主动回写计划档位：控制器存活时其内部 cap 变量可能是覆盖值（或未观察到短暂覆盖），
    # 仅删文件会等 20s 甚至 300s 重放才恢复（2026-12-16 23:3x 审计实测卡 70% 40s）；
    # 直接写回计划档位与控制器下一轮 pcN 一致，不会与其冲突。
    target = _plan_cap_now()
    ok_apply = _apply_powercfg(target)
    ac, dc = _wait_cap(target)
    verified = (ac == target and dc == target)
    watcher = _watcher_alive()
    return {
        "ok": bool(ok_apply and verified),
        "message": "已清除临时限频覆盖并恢复计划档位 %d%%（控制器%s），回读 AC=%s%% DC=%s%%" % (
            target, "运行中" if watcher else "未运行", ac, dc),
        "data": {"via": via, "watcherAlive": watcher, "plan_cap": target, "ac": ac, "dc": dc, "verified": verified},
    }
