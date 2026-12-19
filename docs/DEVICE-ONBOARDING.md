# 逐设备接入指南（后续逐个建立控制）

目标：任意设备都通过同一个 `node_agent.py`（纯 Python stdlib，无第三方依赖，~15MB 内存）接入：
- 指标上报：`POST /api/v1/ingest`（每 `--interval` 秒；离线进内存队列，恢复补传，最多 500 条）
- 任务执行：`POST /api/v1/worker/claim` 拉取任务 → `sh -c` 执行 → `POST /api/v1/worker/complete` 回传
- 安全：用 `data/worker.token`（无 control 权限）；脚本含 `reboot|poweroff|fastboot|shutdown` 会被 agent 侧硬拒（exit 126）。

前置（所有设备）：加入 tailnet（能访问 `https://wu-<pi-node>.<tailnet>.ts.net:10003/health` 返回 200）。

## 1. <pi-node>（已完成）
```bash
scp node_agent.py <pi-node>:~/zongkongtai/node_agent.py
ssh <pi-node> "cd ~/zongkongtai && nohup python3 node_agent.py \
  --hub https://wu-<pi-node>.<tailnet>.ts.net:10003 \
  --token <worker-token> --device pi --caps pi,linux,compute --interval 20 \
  > agent.log 2>&1 & echo \$! > agent.pid"
```
- 查看：`ssh <pi-node> "tail -5 ~/zongkongtai/agent.log"`
- 停止：`ssh <pi-node> "kill \$(cat ~/zongkongtai/agent.pid)"`
- 固化（建议后续）：在 Pi 建 `~/.config/systemd/user/zongkongtai-agent.service` + `loginctl enable-linger <user>` 实现开机自启（本轮先用 nohup 验证，未改 systemd）。

## 2. Pad8Pro（piano，小米平板 8 Pro）— 待接入
现状：骁龙 8 Elite / HyperOS3 / 无 KVM；已有 `tiny_container`（proot Debian 13）+ Termux:X11；当前不在 WU 可达通道内。
步骤建议：
1. 平板上装 Tailscale（Android 版）并登录同一 tailnet（节点名建议 `pad8pro`）。
2. 在 Termux（或 tiny_container 的 Debian）里：`pkg install python` 或 Debian 自带 python3。
3. 推 `node_agent.py`（adb push 到 /sdcard 或 tailnet scp），运行：
   `python3 node_agent.py --hub https://wu-<pi-node>.<tailnet>.ts.net:10003 --token <worker-token> --device pad8 --caps pad8,pad8pro,linux,compute --interval 20`
4. Termux 保活：`termux-wake-lock`；若用 proot 容器，注意宿主休眠会冻结；重启后需重新拉起（后续可写 `~/.termux/boot/` 启动脚本）。
5. 控制台侧：`/api/v1/ingest` 接受 `device="pad8"`，首页 `Pad8Pro` 卡会自动变在线并显示 CPU/内存/温度（取 `/sys/class/thermal`，可能需容器的权限）。
6. 任务目标：提交 `target:"pad8"` 即可派给 <pad> agent（当前 UI 下拉未列 pad8，可用 API 或后续加选项）。

## 3. <phone>（<site-b>，ares）— 已可 SSH + 云端心跳，待部署 agent
现状：tailnet `<ts-ip>`（ICMP 不通但 SSH 8022/ADB 5555 通；偶发抖动）；已在跑 5 分钟心跳 `status.json` 到玩客云；root（Magisk）。
步骤：
1. 把 `node_agent.py` 推到 Termux：`scp -P 8022 -i ~/.ssh/id_ed25519_phone node_agent.py u0_a252@<ts-ip>:~/node_agent.py`
2. Termux 有 python 则直接跑；没有可 `pkg install python`（Termux 源）或用 `proot-distro`。
   `nohup python3 node_agent.py --hub https://wu-<pi-node>.<tailnet>.ts.net:10003 --token <worker-token> --device phone --caps phone,linux,compute --interval 30 > agent.log 2>&1 &`
3. 红线：agent 不会执行 reboot/poweroff/fastboot；不要给 <phone> 派这类命令。
4. <phone> 内存偏紧（load 高但 CPU 空闲，7.2/7.7G+swap），只派轻量任务（单线程/低内存）。

## 4. 玩客云（OneCloud，<lan-ip> / tailnet <ts-ip>）— 待接入
现状：无 SSH 凭据；HTTP 面板/网关可用；eMMC 91% 满，USB 盘有空间；19 个 Docker 容器。
步骤建议（任选）：
- Docker 侧：在已有容器管理入口开一个轻量容器跑 `node_agent.py`（镜像可用 `python:3-alpine`，需 tailnet 或 host 网络到 WU 的 10003；注意磁盘放 USB 挂载卷）。
- 或取得 SSH/Portainer exec 后在宿主机以 systemd 跑（python3 已装，若缺可 apt/pip 或容器）。
- 设备 id 用 `onecloud`；`--caps onecloud,linux,compute`；只派极轻任务（CPU 弱、内存 1GB、存储紧）。
- 当前控制台已对它做 HTTP 存活探测与 filehub 设备计数，CPU/内存显示"暂无指标"。

## 5. <site-b>电脑（韩雪松的电脑，tailnet <ts-ip>）— 待凭据
现状：tailnet 在线、TCP 22 开放；用户 `<site-b-user>`；WU 现有密钥 `id_ed25519_wu` 不被接受（Permission denied）。
步骤：
1. 让 <site-b>电脑把 WU 公钥加入 `<site-b-home>\.ssh\authorized_keys`（或用户手动确认）；验证 `ssh <site-b-user>@<ts-ip> hostname`。
2. 之后可在 WU 的 `~/.ssh/config` 加 `Host bhouse-node`，把 `collectors/remote.py` 增加 `collect_bhouse()`（Windows：同 MSI 用 EncodedCommand 取 CPU/内存/GPU/磁盘），并在 `app.py` 线程里 30s 采集一次。
3. 也可在 <site-b>电脑用 Python（Windows）跑 `node_agent.py` 的 Windows 版（当前 node_agent 仅支持 /proc，需要先扩展 psutil 或 PowerShell 采样）。
4. 接入后可在控制台加"远程执行"目标 `bhouse`。

## 6. MSI 台机 — 已接入（SSH 直连）
- 通道：`ssh desktop-direct`（<lan-ip>，1Gbps 直连；另有 tailnet `<hostname> <ts-ip>`）。
- 采集：每 30s 一条 SSH + PowerShell EncodedCommand（CPU/内存/磁盘）+ `nvidia-smi`（GPU 温度/占用/显存）。
- 控制：WOL 走 `wol_send.py`（禁开窗口 23:00-06:40）；关机走 SSH（危险长按）。
- 注意：MSI 当前常有 GPU 任务在跑（占 98%）；不要擅自关机或重启；WOL 在已开机状态发送无害。

## 7. 验收自检
- 设备上线后：控制台首页对应卡片应 `在线` 并出现指标；`/api/v1/jobs` 的 `workers` 里应出现 `<device>-agent` 且 `online:true`。
- 提交一条 `target:<device>` 的 echo 任务，确认 `claimed_by=<device>-agent`、`result.stdout` 含预期字符串。
- 检查 `data/console.db` `samples` 表该设备行数持续增长；曲线页该设备可选且有数据。
