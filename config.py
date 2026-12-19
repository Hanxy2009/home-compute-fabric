# -*- coding: utf-8 -*-
"""总控台（Zongkongtai）全局配置与设备目录。

单进程 FastAPI hub：静态 PWA + REST API + SQLite + 采集/调度/云同步线程。
所有路径以本文件所在目录为根（<home>\\bin\\zongkongtai）。
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
STATIC_DIR = ROOT / "static"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "console.db"
TOKENS_FILE = DATA_DIR / "tokens.json"
ADMIN_TOKEN_FILE = DATA_DIR / "admin.token"
WORKER_TOKEN_FILE = DATA_DIR / "worker.token"

HOST = os.environ.get("CONSOLE_HOST", "127.0.0.1")
PORT = int(os.environ.get("CONSOLE_PORT", "18820"))

# 只读降级开关：CONSOLE_WRITE_ENABLED=0 时所有动作/任务提交/租约返回 403
WRITE_ENABLED = os.environ.get("CONSOLE_WRITE_ENABLED", "1") not in ("0", "false", "False")

# tailnet 免登录：仅信任经 tailscale serve 反代（本机回环 + tailnet Host 或 Tailscale 身份头）的请求；
# 本机 127.0.0.1 直连仍必须带 token（保留 API 安全边界与 worker/admin 分权）。CONSOLE_TRUST_TAILNET=0 关闭。
TRUST_TAILNET = os.environ.get("CONSOLE_TRUST_TAILNET", "1") not in ("0", "false", "False")
TAILNET_HOSTS = ("wu-<pi-node>.<tailnet>.ts.net",)

# 采样与汇总
SAMPLE_INTERVAL_S = int(os.environ.get("CONSOLE_SAMPLE_S", "20"))
REMOTE_INTERVAL_S = int(os.environ.get("CONSOLE_REMOTE_S", "30"))
CLOUD_SYNC_INTERVAL_S = int(os.environ.get("CONSOLE_CLOUD_SYNC_S", "60"))
CLOUD_UPLOAD_INTERVAL_S = int(os.environ.get("CONSOLE_CLOUD_UPLOAD_S", "300"))  # 实际上传周期(秒)；中间只写本地缓冲
TAILSCALE_INTERVAL_S = 60
RAW_RETENTION_DAYS = 8

# 玩客云 filehub（免授权端 8097，已实测 POST /api/fs/upload + GET /dl 可用）
ONECLOUD_BASE = os.environ.get("CONSOLE_ONECLOUD_BASE", "http://<lan-ip>:8097")
ONECLOUD_DIR = "/devices/console"

# 既有服务（只读复用 + 跳转卡）
QWEN4_HEALTH = "http://127.0.0.1:18805/health"
QWEN4_ADMIN_URL = "https://wu-<pi-node>.<tailnet>.ts.net:10001/"
WU_PORTAL_URL = "http://<ts-ip>/"
ONECLOUD_GATEWAY_URL = "http://<ts-ip>:9091/"
ONECLOUD_FILEHUB_URL = "http://<ts-ip>:8097/"
HUNYUAN_HEALTH = "http://127.0.0.1:18830/health"
HUNYUAN_URL = "https://wu-<pi-node>.<tailnet>.ts.net:10002/health"
TAILSCALE_EXE = r"C:\Program Files\Tailscale\tailscale.exe"

# 电源策略真源（只读引用，绝不在此重写窗口判定）
WU_BIN = Path(r"<home>\bin")
WOL_SCRIPT = WU_BIN / "wol_send.py"
POWER_POLICY_PY = WU_BIN / "power_policy.py"
NIGHT_CPU_CTL = WU_BIN / "nightmode" / "night_cpu_ctl.ps1"
MSI_AUTOSHUTDOWN = WU_BIN / "msi_autoshutdown.py"

# PerfHub（WU 既有性能面板 :8897，token 在 perfhub/token.txt；读写同一个 manual_cap.json 覆盖）
PERFHUB_BASE = os.environ.get("CONSOLE_PERFHUB_BASE", "http://127.0.0.1:8897")
PERFHUB_TOKEN_FILE = WU_BIN / "perfhub" / "token.txt"
MANUAL_CAP_FILE = WU_BIN / "nightmode" / "state" / "manual_cap.json"

# MSI 电源参数（与 power_policy.json 一致；执行仍走 wol_send.py）
MSI_MAC = "2C:F0:5D:83:26:1E"
MSI_BROADCAST = "<lan-ip>"
MSI_SSH = "desktop-direct"

# SSH 别名/参数（与 ~/.ssh/config 一致；<phone> 用显式 key/port）
PI_SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "<pi-node>"]
PHONE_SSH = [
    "ssh", "-i", r"<home>\.ssh\id_ed25519_phone", "-p", "8022",
    "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
    "-o", "StrictHostKeyChecking=accept-new", "u0_a252@<ts-ip>",
]
MSI_SSH_CMD = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "desktop-direct"]

# 设备目录：7 个设备（卡片顺序）。online 由采集结果+tailnet 状态动态决定。
DEVICES = [
    {
        "id": "wu", "name": "WU 主机", "subtitle": "i3-9100T · 8GB · 调度/中转", "kind": "host",
        "icon": "wu", "capabilities": ["cpu_throttle", "scheduler", "metrics"],
        "notes": "主控台所在机；夜间 CPU 限频、09:00 定时重启、内存 8GB 小，重任务外派。",
    },
    {
        "id": "msi", "name": "MSI 台机", "subtitle": "GPU 重算力 · 直连 1Gbps", "kind": "host",
        "icon": "msi", "capabilities": ["gpu", "heavy_compute", "wol", "metrics"],
        "notes": "开关机必须走既有闸门（23:00-06:40 禁 WOL）；关机/开机均需二次确认并审计。",
    },
    {
        "id": "phone", "name": "<phone>（<site-b>）", "subtitle": "异地在网 · Termux root", "kind": "mobile",
        "icon": "phone", "capabilities": ["compute", "metrics", "ssh", "adb"],
        "notes": "红线：严禁 reboot/poweroff/fastboot。算力 worker 候选（异地 tailnet 在线）。",
    },
    {
        "id": "pi", "name": "<pi-node>", "subtitle": "Debian · 1.8GB · 轻算力", "kind": "sbc",
        "icon": "pi", "capabilities": ["compute", "metrics", "ssh"],
        "notes": "常驻电源继电器服务 :8337（硬件未插回）；可用作夜间轻任务 worker。",
    },
    {
        "id": "onecloud", "name": "玩客云", "subtitle": "Armbian S805 · 云端汇总", "kind": "cloud",
        "icon": "onecloud", "capabilities": ["cloud_archive", "filehub", "docker"],
        "notes": "无 SSH 凭据（面板走 :9091 网关 SSO）；作为指标/任务产物云端归档与 filehub 通道。",
    },
    {
        "id": "bhouse", "name": "<site-b>电脑", "subtitle": "tailnet · 待接 SSH 凭据", "kind": "host",
        "icon": "bhouse", "capabilities": ["tailnet", "future_compute"],
        "notes": "tailnet <ts-ip> 在线（SSH 22 开放）；缺 SSH 凭据，待逐设备接入。",
    },
    {
        "id": "pad8", "name": "Pad8Pro", "subtitle": "小米平板8 Pro · 待接入", "kind": "tablet",
        "icon": "pad8", "capabilities": ["future_compute"],
        "notes": "骁龙 8 Elite，tiny_container proot Debian/Termux:X11；待部署 node_agent + tailnet。",
    },
]

DEVICE_BY_ID = {d["id"]: d for d in DEVICES}

# 动作冷却（秒）
ACTION_COOLDOWN = {"msi.wol": 60, "msi.shutdown": 300, "pi.reboot": 300, "wu.night_start": 10, "wu.night_stop": 10,
                   "wu.cpu_cap_set": 5, "wu.cpu_cap_clear": 5}
