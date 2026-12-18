# -*- coding: utf-8 -*-
"""SQLite 存储层：采样明细、设备、算力任务、worker、审计、kv。

设计（经 GLM-5.4 评审）：单文件 SQLite WAL，采样主键 (device, ts) 去重；
1h 查原始、24h/7d 按 60s/600s 桶聚合（SQLite 直接 GROUP BY，避免额外物化表）。
"""
import json
import sqlite3
import threading
import time

import config

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  device TEXT NOT NULL,
  ts INTEGER NOT NULL,
  cpu REAL,
  mem_used INTEGER,
  mem_total INTEGER,
  temp REAL,
  gpu REAL,
  gpu_temp REAL,
  extra TEXT,
  PRIMARY KEY (device, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS devices (
  device TEXT PRIMARY KEY,
  first_seen INTEGER,
  last_seen INTEGER,
  meta TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  title TEXT,
  kind TEXT,
  target TEXT,
  payload TEXT,
  status TEXT,
  created_at INTEGER,
  claimed_by TEXT,
  claimed_at INTEGER,
  lease_until INTEGER,
  attempts INTEGER DEFAULT 0,
  result TEXT,
  finished_at INTEGER,
  idempotency_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS workers (
  worker_id TEXT PRIMARY KEY,
  kind TEXT,
  caps TEXT,
  last_seen INTEGER,
  current_job TEXT,
  status TEXT
);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER,
  actor TEXT,
  action TEXT,
  device TEXT,
  detail TEXT,
  ok INTEGER
);

CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT
);
"""


def conn():
    c = sqlite3.connect(str(config.DB_PATH), timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA busy_timeout=8000")
    return c


def init_db():
    with _lock, conn() as c:
        c.executescript(SCHEMA)
        c.commit()


# ---------------------------------------------------------------- samples
def insert_sample(device, ts, data):
    with _lock, conn() as c:
        c.execute(
            """INSERT OR REPLACE INTO samples
               (device, ts, cpu, mem_used, mem_total, temp, gpu, gpu_temp, extra)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                device, int(ts),
                _f(data.get("cpu")), _i(data.get("mem_used_mb")), _i(data.get("mem_total_mb")),
                _f(data.get("temp")), _f(data.get("gpu")), _f(data.get("gpu_temp")),
                json.dumps(data.get("extra") or {}, ensure_ascii=False),
            ),
        )
        now = int(time.time())
        c.execute(
            """INSERT INTO devices(device, first_seen, last_seen, meta) VALUES (?,?,?,?)
               ON CONFLICT(device) DO UPDATE SET last_seen=excluded.last_seen, meta=excluded.meta""",
            (device, now, now, json.dumps(data.get("meta") or {}, ensure_ascii=False)),
        )
        c.commit()


def _f(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        if v is None or v == "":
            return None
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


def latest_samples():
    """每个设备最新一条。"""
    with conn() as c:
        rows = c.execute(
            """SELECT s.* FROM samples s
               JOIN (SELECT device, MAX(ts) AS mts FROM samples GROUP BY device) m
               ON s.device=m.device AND s.ts=m.mts"""
        ).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        try:
            d["extra"] = json.loads(d.get("extra") or "{}")
        except Exception:
            d["extra"] = {}
        out[r["device"]] = d
    return out


def sample_history(device, window="1h"):
    now = int(time.time())
    if window == "1h":
        since, bucket = now - 3600, 0
    elif window == "24h":
        since, bucket = now - 86400, 60
    elif window == "7d":
        since, bucket = now - 7 * 86400, 600
    elif window == "30m":
        since, bucket = now - 1800, 0
    else:
        since, bucket = now - 3600, 0
    with conn() as c:
        if bucket <= 0:
            rows = c.execute(
                """SELECT ts, cpu, mem_used, mem_total, temp, gpu, gpu_temp
                   FROM samples WHERE device=? AND ts>=? ORDER BY ts""",
                (device, since),
            ).fetchall()
        else:
            rows = c.execute(
                """SELECT (ts/?)*? AS ts, AVG(cpu) AS cpu, AVG(mem_used) AS mem_used,
                          AVG(mem_total) AS mem_total, AVG(temp) AS temp,
                          AVG(gpu) AS gpu, AVG(gpu_temp) AS gpu_temp
                   FROM samples WHERE device=? AND ts>=?
                   GROUP BY (ts/?)*? ORDER BY ts""",
                (bucket, bucket, device, since, bucket, bucket),
            ).fetchall()
    ts, cpu, mem_pct, mem_used, temp, gpu, gpu_temp = [], [], [], [], [], [], []
    for r in rows:
        ts.append(r["ts"])
        cpu.append(_round(r["cpu"]))
        mp = None
        if r["mem_used"] is not None and r["mem_total"]:
            mp = _round(100.0 * r["mem_used"] / r["mem_total"])
        mem_pct.append(mp)
        mem_used.append(_round(r["mem_used"]))
        temp.append(_round(r["temp"], 1))
        gpu.append(_round(r["gpu"]))
        gpu_temp.append(_round(r["gpu_temp"], 1))
    return {
        "device": device, "window": window, "bucket_s": bucket, "now": now,
        "ts": ts,
        "series": {"cpu": cpu, "mem_pct": mem_pct, "mem_used": mem_used,
                   "temp": temp, "gpu": gpu, "gpu_temp": gpu_temp},
    }


def _round(v, nd=1):
    if v is None:
        return None
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def prune_old():
    cutoff = int(time.time()) - config.RAW_RETENTION_DAYS * 86400
    with _lock, conn() as c:
        c.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
        c.commit()


def count_samples():
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM samples").fetchone()[0]


# ---------------------------------------------------------------- kv
def kv_get(key, default=None):
    with conn() as c:
        r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r["value"])
    except Exception:
        return default


def kv_set(key, value):
    with _lock, conn() as c:
        c.execute(
            "INSERT INTO kv(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        c.commit()


# ---------------------------------------------------------------- audit
def audit(actor, action, device, detail, ok=True):
    with _lock, conn() as c:
        c.execute(
            "INSERT INTO audit(ts, actor, action, device, detail, ok) VALUES (?,?,?,?,?,?)",
            (int(time.time()), actor, action, device, json.dumps(detail, ensure_ascii=False), 1 if ok else 0),
        )
        c.commit()


def recent_audit(limit=20):
    with conn() as c:
        rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["detail"] = json.loads(d.get("detail") or "{}")
        except Exception:
            pass
        out.append(d)
    return out


# ---------------------------------------------------------------- jobs
def job_create(job_id, title, kind, target, payload, idempotency_key=None):
    with _lock, conn() as c:
        c.execute(
            """INSERT INTO jobs(id,title,kind,target,payload,status,created_at,attempts,idempotency_key)
               VALUES (?,?,?,?,?,'queued',?,0,?)""",
            (job_id, title, kind, target, json.dumps(payload, ensure_ascii=False), int(time.time()), idempotency_key),
        )
        c.commit()


def job_get_by_idem(key):
    with conn() as c:
        r = c.execute("SELECT * FROM jobs WHERE idempotency_key=?", (key,)).fetchone()
    return _job_row(r) if r else None


def _job_row(r):
    d = dict(r)
    try:
        d["payload"] = json.loads(d.get("payload") or "{}")
    except Exception:
        pass
    try:
        d["result"] = json.loads(d.get("result") or "null") if d.get("result") else None
    except Exception:
        pass
    return d


def job_get(job_id):
    with conn() as c:
        r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return _job_row(r) if r else None


def jobs_list(limit=50):
    with conn() as c:
        rows = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [_job_row(r) for r in rows]


def job_claim(worker_id, caps):
    """原子领取一个 queued 任务：target 匹配 worker 或 any。
    caps: list[str] 支持的能力/目标名，如 ["pi","linux"]。返回 task dict 或 None。"""
    now = int(time.time())
    lease = now + 60
    with _lock, conn() as c:
        # 先回收过期租约
        c.execute(
            """UPDATE jobs SET status=CASE WHEN attempts>=2 THEN 'failed' ELSE 'queued' END,
                      claimed_by=NULL, claimed_at=NULL, lease_until=NULL,
                      result=COALESCE(result, ?)
               WHERE status='running' AND lease_until IS NOT NULL AND lease_until < ?""",
            (json.dumps({"error": "lease_expired"}), now),
        )
        rows = c.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at ASC",
        ).fetchall()
        caps_set = set(caps or [])
        pick = None
        for r in rows:
            tgt = r["target"] or "any"
            if tgt in ("any", "") or tgt in caps_set:
                pick = r
                break
        if pick is None:
            c.commit()
            return None
        c.execute(
            """UPDATE jobs SET status='running', claimed_by=?, claimed_at=?, lease_until=?,
                      attempts=attempts+1 WHERE id=? AND status='queued'""",
            (worker_id, now, lease, pick["id"]),
        )
        c.commit()
        r = c.execute("SELECT * FROM jobs WHERE id=?", (pick["id"],)).fetchone()
    return _job_row(r) if r else None


def job_heartbeat(task_id, worker_id, lease_s=60):
    now = int(time.time())
    with _lock, conn() as c:
        c.execute(
            "UPDATE jobs SET lease_until=? WHERE id=? AND claimed_by=? AND status='running'",
            (now + lease_s, task_id, worker_id),
        )
        c.commit()


def job_complete(task_id, worker_id, ok, exit_code, stdout="", stderr="", extra=None):
    now = int(time.time())
    result = {"ok": bool(ok), "exit_code": exit_code,
              "stdout": (stdout or "")[-8000:], "stderr": (stderr or "")[-4000:],
              "extra": extra or {}}
    with _lock, conn() as c:
        c.execute(
            """UPDATE jobs SET status=?, result=?, finished_at=?, lease_until=NULL
               WHERE id=? AND claimed_by=?""",
            ("done" if ok else "failed", json.dumps(result, ensure_ascii=False), now, task_id, worker_id),
        )
        c.commit()
    return job_get(task_id)


def job_cancel(job_id):
    with _lock, conn() as c:
        c.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE id=? AND status IN ('queued','running')",
                  (int(time.time()), job_id))
        c.commit()


def workers_upsert(worker_id, kind, caps, status="idle", current_job=None):
    with _lock, conn() as c:
        c.execute(
            """INSERT INTO workers(worker_id, kind, caps, last_seen, current_job, status)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(worker_id) DO UPDATE SET kind=excluded.kind, caps=excluded.caps,
                 last_seen=excluded.last_seen, current_job=excluded.current_job, status=excluded.status""",
            (worker_id, kind, json.dumps(caps or [], ensure_ascii=False), int(time.time()), current_job, status),
        )
        c.commit()


def workers_list():
    with conn() as c:
        rows = c.execute("SELECT * FROM workers ORDER BY last_seen DESC").fetchall()
    out = []
    now = int(time.time())
    for r in rows:
        d = dict(r)
        d["online"] = (now - (d.get("last_seen") or 0)) <= 120
        try:
            d["caps"] = json.loads(d.get("caps") or "[]")
        except Exception:
            d["caps"] = []
        out.append(d)
    return out


def job_counts():
    with conn() as c:
        rows = c.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}
