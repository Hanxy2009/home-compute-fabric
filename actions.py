# -*- coding: utf-8 -*-
"""设备动作注册表与执行（唯一写入口）。

安全模型（GLM-5.4 评审）：
- argv 白名单 + shell=False 固定命令；不接自由文本。
- WOL 只调用既有 wol_send.py（闸门内建，23:00-06:40 退出码 2），本模块零魔术包代码。
- <phone> 硬禁令：任何 reboot/poweroff/fastboot 均无动作项。
- 写操作：确认回显 confirm==action_id + 冷却 + 审计（intent/outcome 两行）。
"""
import json
import re
import socket
import subprocess
import sys
import threading
import time

import config
import db
import perfhub_client
from collectors import remote

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_last_run = {}
_run_lock = threading.Lock()
# 算力任务通道红线（verifier P1 修复）：任意 shell 任务不得触发重启/关机/绕过 WOL 闸门
JOB_FORBIDDEN = re.compile(
    r"(reboot|poweroff|fastboot|shutdown|halt\b|svc\s+power|wol_send)",
    re.IGNORECASE,
)

# 动作元数据：id -> dict(device, label, kind=read|control|danger, desc)
ACTIONS = [
    {"id": "wu.night_status", "device": "wu", "label": "限频状态", "kind": "read", "desc": "查看夜间 CPU 限频状态（night_cpu_ctl status）"},
    {"id": "wu.cpu_cap_status", "device": "wu", "label": "CPU 最大速率", "kind": "read", "desc": "查询当前处理器最大状态 PROCTHROTTLEMAX（AC/DC %）与 PerfHub 实时状态"},
    {"id": "wu.perf_status", "device": "wu", "label": "PerfHub 状态", "kind": "read", "desc": "读取 PerfHub（实际频率/上限/临时覆盖/夜间计划/控制器）"},
    {"id": "wu.cpu_cap_set", "device": "wu", "label": "应用 CPU 限频", "kind": "control", "desc": "按滑块设置处理器最大状态（20-100% 步进5）+ 时长（10/30/60/240/1440 分钟 或 0=直到清除；复用 PerfHub /api/cap）"},
    {"id": "wu.cpu_cap_clear", "device": "wu", "label": "清除临时限频", "kind": "control", "desc": "清除 manual_cap.json 临时覆盖并立即恢复当前计划档位（控制器运行时同样回写计划档位）"},
    {"id": "wu.night_start", "device": "wu", "label": "开启夜间限频", "kind": "control", "desc": "进入夜间限频控制器（窗口内生效；白天无操作）"},
    {"id": "wu.night_stop", "device": "wu", "label": "停止夜间控制器", "kind": "control", "desc": "停止夜间控制器并恢复原始电源设置"},
    {"id": "wu.collect_now", "device": "wu", "label": "立即采集", "kind": "read", "desc": "立刻采集一轮 WU 指标"},
    {"id": "wu.cloud_sync_now", "device": "wu", "label": "立即云同步", "kind": "read", "desc": "立刻把快照/历史推送到玩客云归档"},
    {"id": "msi.wol", "device": "msi", "label": "WOL 开机", "kind": "control", "desc": "经 wol_send.py 发魔术包（禁开窗口 23:00-06:40 会被拒绝）"},
    {"id": "msi.shutdown", "device": "msi", "label": "关机 MSI", "kind": "danger", "desc": "SSH 直接关机（需长按确认并审计；不可逆，先用 WOL 可开回）"},
    {"id": "phone.refresh", "device": "phone", "label": "刷新云端心跳", "kind": "read", "desc": "从玩客云读取 <phone> 每 5 分钟上传的 status.json"},
    {"id": "pi.ping", "device": "pi", "label": "SSH 探测", "kind": "read", "desc": "SSH 只读探测 Pi 主机名/负载"},
    {"id": "pi.relay_status", "device": "pi", "label": "继电器服务", "kind": "read", "desc": "查看 power-relay 服务状态"},
    {"id": "pi.reboot", "device": "pi", "label": "重启 Pi", "kind": "danger", "desc": "重启树莓派（不可逆，长按确认）"},
    {"id": "onecloud.check", "device": "onecloud", "label": "网络探测", "kind": "read", "desc": "探测玩客云 :9091 网关与 filehub"},
    {"id": "bhouse.probe", "device": "bhouse", "label": "Tailnet 探测", "kind": "read", "desc": "检查 <site-b>电脑 tailnet 状态与 22 端口"},
]

ACTION_BY_ID = {a["id"]: a for a in ACTIONS}
PHONE_FORBIDDEN = ("reboot", "poweroff", "fastboot", "hold")


def _run(argv, timeout=20, input_bytes=None):
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, input=input_bytes,
                           creationflags=NO_WINDOW)
        return r.returncode, (r.stdout or b"").decode("utf-8", errors="replace"), \
            (r.stderr or b"").decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:
        return 1, "", str(e)


def _cpu_cap_get():
    """读当前处理器最大状态 PROCTHROTTLEMAX（powercfg 输出为 GBK；取最后两个 0x 索引即 AC/DC 当前值）。"""
    import re
    try:
        r = subprocess.run(["powercfg", "/query", "SCHEME_CURRENT", "SUB_PROCESSOR", "PROCTHROTTLEMAX"],
                           capture_output=True, timeout=10, creationflags=NO_WINDOW)
        txt = (r.stdout or b"").decode("gbk", errors="replace")
        vals = re.findall(r"0x([0-9a-fA-F]{8})", txt)
        if len(vals) >= 2:
            return int(vals[-2], 16), int(vals[-1], 16), r.returncode
        return None, None, r.returncode
    except Exception:
        return None, None, 1


def wol_policy():
    """读取既有 power_policy 的唯一真源（只读）。"""
    try:
        if str(config.WU_BIN) not in sys.path:
            sys.path.insert(0, str(config.WU_BIN))
        import power_policy
        ok, msg = power_policy.describe()
        return {"allowed": bool(ok), "reason": msg, "window": power_policy.window_text()}
    except Exception as e:
        return {"allowed": False, "reason": "策略读取失败，保守拒绝: %s" % e, "window": "23:00 - 06:40"}


def actions_for_device(device_id):
    out = []
    pol = wol_policy() if device_id == "msi" else None
    for a in ACTIONS:
        if a["device"] != device_id:
            continue
        item = {"id": a["id"], "label": a["label"], "kind": a["kind"], "desc": a["desc"], "disabled": False, "reason": ""}
        if a["id"] == "msi.wol" and pol and not pol["allowed"]:
            item["disabled"] = True
            item["reason"] = pol["reason"]
        out.append(item)
    if device_id == "phone":
        out.append({"id": "_policy", "label": "禁令", "kind": "note", "disabled": True,
                    "reason": "严禁 reboot/poweroff/fastboot（用户硬性规则）", "desc": ""})
    if device_id == "pad8":
        out.append({"id": "_onboard", "label": "待接入", "kind": "note", "disabled": True,
                    "reason": "待部署 node_agent（tailnet/Termux）", "desc": ""})
    return out


def _validate_cap_params(params):
    try:
        cap = int(params.get("cap"))
        minutes = float(params.get("minutes") or 0)
    except (TypeError, ValueError):
        return "参数错误：需要 cap(int 20-100, 步进 5) 与 minutes(0/10/30/60/240/1440)"
    if not (20 <= cap <= 100) or cap % 5 != 0:
        return "cap 仅允许 20..100 且步进 5"
    if minutes not in (0, 10, 30, 60, 240, 1440):
        return "minutes 仅允许 0/10/30/60/240/1440"
    return ""


def _reserve_cooldown(action_id):
    """原子检查+占位冷却（verifier P1 修复：并发请求不能绕过冷却）。"""
    cd = config.ACTION_COOLDOWN.get(action_id, 0)
    if cd <= 0:
        return True, 0
    with _run_lock:
        last = _last_run.get(action_id, 0)
        remain = int(cd - (time.time() - last))
        if remain > 0:
            return False, remain
        _last_run[action_id] = time.time()
    return True, 0


def execute(action_id, runtime=None, actor="admin", confirm="", reason="", params=None):
    a = ACTION_BY_ID.get(action_id)
    if not a:
        return {"ok": False, "message": "未知动作: %s" % action_id}
    if any(x in action_id.lower() for x in PHONE_FORBIDDEN):
        return {"ok": False, "message": "<phone> 禁令：禁止 reboot/poweroff/fastboot"}
    if a["kind"] in ("control", "danger"):
        if confirm != action_id:
            return {"ok": False, "message": "缺少确认回显 confirm=%s" % action_id}
        if action_id == "wu.cpu_cap_set":
            vp = _validate_cap_params(params or {})
            if vp:
                return {"ok": False, "message": vp}
        ok_cd, remain = _reserve_cooldown(action_id)
        if not ok_cd:
            return {"ok": False, "message": "冷却中，还需 %ds" % remain}
    db.audit(actor, action_id, a["device"], {"phase": "intent", "reason": reason, "params": params or {}}, True)
    try:
        res = _dispatch(action_id, runtime, actor, reason, params or {})
    except Exception as e:
        res = {"ok": False, "message": "执行异常: %s" % e}
    _d = res.get("data") if isinstance(res.get("data"), dict) else {}
    db.audit(actor, action_id, a["device"], {"phase": "outcome", "ok": res.get("ok"), "message": res.get("message"),
                                              "via": _d.get("via")}, bool(res.get("ok")))
    return res


def _dispatch(action_id, runtime, actor, reason, params=None):
    if action_id == "wu.night_status":
        rc, out, err = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                             "-File", str(config.NIGHT_CPU_CTL), "-Action", "status"], timeout=30)
        data = {}
        for line in out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                data[k.strip()] = v.strip()
        return {"ok": rc == 0, "message": "限频状态: cap=%s load=%s" % (data.get("current_cap"), data.get("cpu_load")), "data": data, "stdout": out}

    if action_id == "wu.cpu_cap_status":
        ac, dc, rc = _cpu_cap_get()
        if rc != 0 or ac is None:
            return {"ok": False, "message": "读取 CPU 最大状态失败"}
        perf = perfhub_client.status() or {}
        return {"ok": True, "message": "CPU 最大状态 AC=%s%% DC=%s%%" % (ac, dc),
                "data": {"ac": ac, "dc": dc, "perf": perf}}

    if action_id == "wu.perf_status":
        st = perfhub_client.status(compact=False)
        if not st:
            return {"ok": False, "message": "PerfHub 不可达（127.0.0.1:8897）"}
        return {"ok": True, "message": "CPU 上限 AC=%s%% DC=%s%% · 频率 %s MHz · 覆盖 %s" % (
            st.get("ac"), st.get("dc"), st.get("freq"),
            ("%s%% (%ss)" % (st["override"].get("cap"), st["override"].get("remaining_s")) if st.get("override") else "无")),
            "data": st}

    if action_id == "wu.cpu_cap_set":
        params = params or {}
        try:
            cap = int(params.get("cap"))
            minutes = float(params.get("minutes") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "message": "参数错误：需要 cap(int 20-100, 步进 5) 与 minutes(0/10/30/60/240)"}
        err = _validate_cap_params({"cap": cap, "minutes": minutes})
        if err:
            return {"ok": False, "message": err}
        return perfhub_client.set_cap(cap, minutes)

    if action_id == "wu.cpu_cap_clear":
        return perfhub_client.clear_cap()

    if action_id == "wu.night_start":
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(config.NIGHT_CPU_CTL), "-Action", "start"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
            )
            return {"ok": True, "message": "已提交启动夜间限频控制器（窗口外会自动退出；窗口内生效）"}
        except Exception as e:
            return {"ok": False, "message": "启动失败: %s" % e}

    if action_id == "wu.night_stop":
        rc, out, err = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                             "-File", str(config.NIGHT_CPU_CTL), "-Action", "stop"], timeout=45)
        return {"ok": rc == 0, "message": "已请求停止夜间限频并恢复原设置", "stdout": out[-500:]}

    if action_id == "wu.collect_now":
        if runtime and hasattr(runtime, "collect_wu_now"):
            return runtime.collect_wu_now()
        return {"ok": False, "message": "采集器未就绪"}

    if action_id == "wu.cloud_sync_now":
        if runtime and hasattr(runtime, "cloud_sync_now"):
            return runtime.cloud_sync_now()
        return {"ok": False, "message": "云同步未就绪"}

    if action_id == "msi.wol":
        rc, out, err = _run([sys.executable, str(config.WOL_SCRIPT), config.MSI_MAC, config.MSI_BROADCAST], timeout=20)
        ok = rc == 0
        msg = out.strip() or err.strip() or ("rc=%s" % rc)
        if rc == 2:
            msg = "禁开机窗口拒绝: " + msg
        return {"ok": ok, "message": msg[-400:], "data": {"rc": rc, "stdout": out[-500:], "stderr": err[-300:]}}

    if action_id == "msi.shutdown":
        rc, out, err = _run(config.MSI_SSH_CMD + ["shutdown /s /f /t 5"], timeout=15)
        return {"ok": rc == 0, "message": ("已发送关机指令（5 秒后）" if rc == 0 else ("关机失败: " + (err or out)[-300:]))}

    if action_id == "phone.refresh":
        h = remote.phone_cloud_health()
        if not h:
            return {"ok": False, "message": "玩客云上暂无 <phone> status.json"}
        return {"ok": True, "message": "<phone> 心跳 ts=%s 电量=%s%%" % (h.get("ts"), (h.get("battery") or {}).get("level")), "data": h}

    if action_id == "pi.ping":
        rc, out, err = _run(config.PI_SSH + ["hostname; uptime"], timeout=15)
        return {"ok": rc == 0, "message": (out.strip() or err.strip())[-300:]}

    if action_id == "pi.relay_status":
        rc, out, err = _run(config.PI_SSH + ["systemctl is-active power-relay 2>&1; ss -ltn 2>/dev/null | grep -c ':8337 ' || true"], timeout=15)
        return {"ok": rc == 0, "message": (out.strip() or err.strip())[-300:]}

    if action_id == "pi.reboot":
        rc, out, err = _run(config.PI_SSH + ["sudo -n reboot 2>&1 || rebound=1; echo rc=$?; reboot 2>&1 || true"], timeout=15)
        return {"ok": rc == 0, "message": "已发送重启指令（若权限不足会返回错误）: " + (out.strip() or err.strip())[-200:]}

    if action_id == "onecloud.check":
        d = remote.collect_onecloud()
        if not d:
            return {"ok": False, "message": "玩客云 HTTP 探测失败"}
        ex = d.get("extra", {})
        return {"ok": ex.get("gateway_ok", False), "message": "网关 %s / filehub 设备数 %s" % (ex.get("gateway_http"), ex.get("filehub_devices")), "data": ex}

    if action_id == "bhouse.probe":
        peers = remote.tailscale_peers(force=True)
        online = peers.get("韩雪松的电脑", False)
        port22 = False
        try:
            s = socket.socket()
            s.settimeout(3)
            s.connect(("<ts-ip>", 22))
            port22 = True
            s.close()
        except Exception:
            pass
        return {"ok": online, "message": "tailnet=%s, TCP22=%s（SSH 凭据待接入）" % (online, port22),
                "data": {"tailnet": online, "tcp22": port22}}

    return {"ok": False, "message": "动作未实现: %s" % action_id}
