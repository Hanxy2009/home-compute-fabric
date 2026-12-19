#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dispatch.py -- 综合算力网络一键派发（供任意 ZCode 会话/脚本调用）

用法:
  python dispatch.py run --target pi --title "任务标题" --script-file job.sh [--timeout 60] [--wait 180]
  python dispatch.py submit --target any --title "..." --script-file job.sh   # 只提交，打印 job id
  python dispatch.py wait <job_id> [--wait 180]                               # 轮询直到 done/failed
  python dispatch.py status [job_id]                                          # 队列统计 / 单任务详情
  python dispatch.py list [--limit 10]                                        # 最近任务

行为:
  - hub 默认 http://127.0.0.1:18820（可用环境变量 CONSOLE_HUB 覆盖）；
    token 自动读 data\\admin.token，无需传入。
  - --target any 优先 Pi；设备离线任务自动留队，等 node_agent/relay 领取。
  - run = submit + wait，结束时打印 stdout/stderr，退出码 0=成功 1=失败 2=超时未完成。
  - 红线沿用服务端/node_agent：reboot/poweroff/fastboot/shutdown 等脚本会被 400 拒绝。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HUB = os.environ.get("CONSOLE_HUB", "http://127.0.0.1:18820").rstrip("/")
TOKEN_FILE = ROOT / "data" / "admin.token"


def _token():
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def api(method, path, body=None, timeout=15):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(HUB + path, data=data, method=method, headers={
        "Authorization": "Bearer " + _token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="replace")
        try:
            return r.status, json.loads(raw)
        except Exception:
            return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return 0, {"error": str(e)[:160]}


def _submit_job(a):
    """提交并返回 (job_id, duplicate)；失败返回 (None, 错误文本)。"""
    script = a.script_file and Path(a.script_file).read_text(encoding="utf-8") or a.script
    if not script or not script.strip():
        return None, "--script-file 或 --script 至少一个且非空"
    st, d = api("POST", "/api/v1/jobs", {"title": a.title, "target": a.target,
                                         "script": script, "timeout_s": a.timeout})
    if st != 200:
        return None, "http=%s %s" % (st, str(d)[:300])
    job = d.get("job") or {}
    jid = job.get("id")
    if not jid:
        return None, "响应无 job id"
    print("JOB %s status=%s target=%s%s" % (jid, job.get("status"), job.get("target"),
                                            " (duplicate)" if d.get("duplicate") else ""))
    return jid, None


def cmd_submit(a):
    jid, err = _submit_job(a)
    if err:
        print("ERROR submit: %s" % err, file=sys.stderr)
        return 1
    return 0


def cmd_wait(a):
    deadline = time.time() + a.wait
    last = None
    while time.time() < deadline:
        st, j = api("GET", "/api/v1/jobs/" + a.job_id)
        if st != 200:
            print("ERROR http=%s %s" % (st, str(j)[:200]), file=sys.stderr)
            return 1
        last = j
        if j.get("status") in ("done", "failed", "cancelled"):
            break
        time.sleep(2)
    if not last:
        print("ERROR no response", file=sys.stderr)
        return 1
    st_j = last.get("status")
    r = last.get("result") or {}
    out = (r.get("stdout") or "").strip()
    err = (r.get("stderr") or "").strip()
    print("JOB %s status=%s exit=%s claimed_by=%s executed_on=%s" % (
        last.get("id"), st_j, r.get("exit_code"), last.get("claimed_by"),
        (r.get("extra") or {}).get("executed_on")))
    if out:
        print("--- stdout ---\n%s" % out[-3000:])
    if err:
        print("--- stderr ---\n%s" % err[-1200:])
    if st_j == "done" and r.get("ok"):
        return 0
    if st_j in ("done", "failed", "cancelled"):
        return 1
    print("TIMEOUT: 任务仍未完成（留在队列，可再次 wait）", file=sys.stderr)
    return 2


def cmd_run(a):
    jid, err = _submit_job(a)
    if err:
        print("ERROR submit: %s" % err, file=sys.stderr)
        return 1
    return cmd_wait(argparse.Namespace(job_id=jid, wait=a.wait))


def cmd_status(a):
    if a.job_id:
        st, j = api("GET", "/api/v1/jobs/" + a.job_id)
        print(json.dumps(j, ensure_ascii=False, indent=1)[:3000] if st == 200 else "http=%s" % st)
        return 0 if st == 200 else 1
    st, d = api("GET", "/api/v1/jobs?limit=1")
    if st != 200:
        print("ERROR http=%s" % st, file=sys.stderr)
        return 1
    print("counts=%s workers=%s" % (d.get("counts"), [(w.get("worker_id"), w.get("online"), w.get("status")) for w in d.get("workers", [])]))
    return 0


def cmd_list(a):
    st, d = api("GET", "/api/v1/jobs?limit=%d" % a.limit)
    if st != 200:
        print("ERROR http=%s" % st, file=sys.stderr)
        return 1
    for j in d.get("jobs", []):
        r = j.get("result") or {}
        print("%s [%s] target=%s %s" % (j.get("id"), j.get("status"), j.get("target"), j.get("title")))
        if r.get("stdout"):
            print("   " + r["stdout"].strip().splitlines()[0][:100])
    return 0


def main():
    ap = argparse.ArgumentParser(description="总控台算力网络派发")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("--target", default="any", choices=["any", "pi", "phone", "msi", "wu"], help="目标设备（any 优先 Pi）")
        p.add_argument("--title", required=True, help="任务标题")
        p.add_argument("--script-file", help="脚本文件路径（UTF-8）")
        p.add_argument("--script", help="内联脚本（与 --script-file 二选一）")
        p.add_argument("--timeout", type=int, default=60, help="脚本执行超时秒（5-600）")

    p = sub.add_parser("run", help="提交并等待完成")
    add_common(p)
    p.add_argument("--wait", type=int, default=180, help="最长等待秒")

    p = sub.add_parser("submit", help="只提交")
    add_common(p)

    p = sub.add_parser("wait", help="等待任务完成")
    p.add_argument("job_id")
    p.add_argument("--wait", type=int, default=180)

    p = sub.add_parser("status", help="队列统计或任务详情")
    p.add_argument("job_id", nargs="?", default=None)

    p = sub.add_parser("list", help="最近任务列表")
    p.add_argument("--limit", type=int, default=10)

    a = ap.parse_args()
    if a.cmd == "run":
        sys.exit(cmd_run(a))
    elif a.cmd == "submit":
        sys.exit(cmd_submit(a))
    elif a.cmd == "wait":
        sys.exit(cmd_wait(a))
    elif a.cmd == "status":
        sys.exit(cmd_status(a))
    elif a.cmd == "list":
        sys.exit(cmd_list(a))


if __name__ == "__main__":
    main()
