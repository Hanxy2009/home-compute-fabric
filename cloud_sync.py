# -*- coding: utf-8 -*-
"""云端汇总：把快照 + 最近历史推送到玩客云 filehub（/devices/console/）。

通道（2026-12-16 实测）：POST {ONECLOUD_BASE}/api/fs/upload?dir=/devices/console&name=xx
坑（2026-12-16 实测）：filehub 对同名文件不会覆盖，而是自动改名为 name-1/name-2…；
因此上传文件名必须自带时间戳（snap-YYYYMMDD-HHMMSS.json），避免文件爆炸。
校验：GET {ONECLOUD_BASE}/dl?path=/devices/console/<本次文件名> 回读比对。
WU 本地保留 data/cloud_history.jsonl 作为断网缓冲（每次调用追加），恢复后自动补传。
"""
import datetime
import json
import threading
import time
import urllib.parse
import urllib.request

import config
import db

_local_lock = threading.Lock()
UPLOAD_EVERY_S = int(getattr(config, "CLOUD_UPLOAD_INTERVAL_S", 300))


def _http_post(url, data_bytes, timeout=10):
    req = urllib.request.Request(url, data=data_bytes, method="POST",
                                 headers={"Content-Type": "application/octet-stream",
                                          "User-Agent": "zongkongtai-cloudsync/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", errors="replace")


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "zongkongtai-cloudsync/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", errors="replace")


def build_snapshot():
    latest = db.latest_samples()
    devices = {}
    # 覆盖全部 7 个配置设备：无采样的（离线/未接入）写 null + seen:false，避免云端快照漏设备（混元审计 T2）
    for meta in config.DEVICES:
        did = meta["id"]
        d = latest.get(did)
        if d:
            # offpeak-20261217-T06: latest_samples 返回 SQLite 列名 mem_used/mem_total（此前读 *_mb 恒 None）
            mu = d.get("mem_used") if d.get("mem_used") is not None else d.get("mem_used_mb")
            mt = d.get("mem_total") if d.get("mem_total") is not None else d.get("mem_total_mb")
            devices[did] = {
                "seen": True,
                "ts": d.get("ts"), "cpu": d.get("cpu"),
                "mem_used_mb": mu, "mem_total_mb": mt,
                "temp": d.get("temp"), "gpu": d.get("gpu"), "gpu_temp": d.get("gpu_temp"),
                "extra": d.get("extra") or {},
            }
        else:
            devices[did] = {
                "seen": False, "ts": None, "cpu": None, "mem_used_mb": None, "mem_total_mb": None,
                "temp": None, "gpu": None, "gpu_temp": None,
                "extra": {"note": "no samples (offline or not onboarded)"},
            }
    now = int(time.time())
    return {
        "ts": now, "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "schema": "zongkongtai.snapshot.v1", "host": "wu", "devices": devices,
        "policy": {"wol_window": "23:00-06:40"},
    }


def _append_history(snap):
    path = config.DATA_DIR / "cloud_history.jsonl"
    line = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
    with _local_lock:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            # 控制本地文件大小：保留最近 3000 行
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > 3000:
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(lines[-3000:])
        except Exception:
            pass
    return path


def _recent_lines(n=30):
    try:
        with open(config.DATA_DIR / "cloud_history.jsonl", "r", encoding="utf-8") as f:
            lines = f.readlines()[-n:]
        return [json.loads(x) for x in lines if x.strip()]
    except Exception:
        return []


def sync_once(force=False):
    prev = db.kv_get("cloud_sync", {}) or {}
    now = int(time.time())
    snap = build_snapshot()
    _append_history(snap)
    if not force and prev.get("ok") and (now - prev.get("ts", 0) < UPLOAD_EVERY_S):
        # 未到上传周期：只记本地缓冲，不刷云端
        return {"ts": now, "ok": True, "skipped": True, "detail": "本地缓冲写入；距下次上传 %ds" % max(0, UPLOAD_EVERY_S - (now - prev.get("ts", 0))), "last_upload": prev.get("ts")}
    result = {"ts": now, "ok": False, "detail": "", "bytes": 0}
    try:
        payload = dict(snap)
        payload["recent"] = _recent_lines(30)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        fname = "snap-" + time.strftime("%Y%m%d-%H%M%S") + ".json"
        url = config.ONECLOUD_BASE + "/api/fs/upload?dir=" + urllib.parse.quote(config.ONECLOUD_DIR) + "&name=" + urllib.parse.quote(fname)
        st, txt = _http_post(url, body)
        result["bytes"] = len(body)
        result["file"] = fname
        result["snapshot_http"] = st
        if st != 200 or '"ok"' not in txt:
            raise RuntimeError("upload failed: http=%s body=%s" % (st, txt[:200]))
        # 回读校验：读本次上传的文件名，比对 ts
        try:
            st3, txt3 = _http_get(config.ONECLOUD_BASE + "/dl?path=" + urllib.parse.quote(config.ONECLOUD_DIR + "/" + fname))
            ok3 = False
            if st3 == 200 and "zongkongtai.snapshot.v1" in txt3:
                j3 = json.loads(txt3)
                ok3 = j3.get("ts") == snap["ts"] and len(j3.get("devices") or {}) >= 1
            result["verified"] = bool(ok3)
        except Exception as e:
            result["verified"] = False
            result["verify_error"] = str(e)[:120]
        result["ok"] = True
        result["detail"] = "已上传 %s (%.1fKB，%d 设备，含近 %d 条历史)，回读%s" % (
            fname, len(body) / 1024.0, len(snap.get("devices") or {}), len(payload.get("recent") or []),
            "通过" if result.get("verified") else "未确认")
    except Exception as e:
        result["detail"] = "云同步失败（本地已缓存待补传）: %s" % str(e)[:200]
        if prev.get("file"):
            result["last_file"] = prev.get("file")
            result["last_upload"] = prev.get("ts")
    db.kv_set("cloud_sync", result)
    return result


if __name__ == "__main__":
    print(json.dumps(sync_once(force=True), ensure_ascii=False))
