# 家庭多设备总控台（zongkongtai）

> WU 主机上的轻量总控 hub：单进程 FastAPI + SQLite + 移动端优先 PWA。
> 主控制端：<phone>（tailnet 内访问 HTTPS，可"添加到主屏幕"作 PWA）。
> 设计评审：GLM-5.4（架构/成本/安全） + opus-5.5（产品/移动端 UX） + research（开源调研）；前端 HTML/CSS 由混元子代理（hy4flash-free）生成。

## 1. 快速访问

- 手机（<phone>，tailnet）：<https://wu-<pi-node>.<tailnet>.ts.net:10003/> （tailscale serve 仅 tailnet，自带 TLS，PWA 可用）
- 本机调试：<http://127.0.0.1:18820/>
- **tailnet 免登录**：<phone> 在 tailnet 内直接打开 https://wu-<pi-node>.<tailnet>.ts.net:10003/ 即自动进入（tailscale serve 注入 `Tailscale-User-Login` 等身份头，前端经 `/api/v1/bootstrap` 自动取会话）。
- 本机 `http://127.0.0.1:18820` 仍要令牌：`<home>\bin\zongkongtai\data\admin.token`（或 `/?token=<admin-token>` 一次登录存 localStorage）。关闭免登录：环境变量 `CONSOLE_TRUST_TAILNET=0` 后重启。
- worker 令牌：`data\worker.token`（只给 node_agent / 设备端，不能执行控制类动作，HTTP 403 已验证）

## 2. 功能总览

| 模块 | 说明 |
|---|---|
| 首页 | 概览芯片（在线数/均 CPU/均内存/云同步/WOL 窗口）→ 告警带 → 7 设备双列卡 → 既有控制台跳转卡 → 快捷动作（WOL/提交任务/云同步/立即采集） |
| 设备 | 按设备列表 → 详情页：CPU/内存/温度/GPU/磁盘/电量大字块 + 进度条 + 扩展信息 + 控制按钮（危险动作红色边框 + 长按 1.2s 确认 + 审计） |
| 监控 | ECharts 曲线（本地静态文件，无 CDN）：设备/指标/时间窗（1h/24h/7d）切换；最多叠加 3 指标；触摸 tooltip + 双指缩放；下方当前/均值/最低/最高统计 |
| 任务 | 算力统一调度：提交 shell 任务（目标 any/pi/phone/msi/wu）→ 队列/历史/输出（queued/running 可点取消）→ Worker 节点列表 |
| 既有控制台 | Qwen4 管理台（:10001） / 玩客云网关（:9091） / WU 门户（:80） / 混元桥（:10002）：跳转卡 + 后台健康探测 |
| 云端汇总 | 每 60s 写本地缓冲；每 5 分钟上传 `snap-YYYYMMDD-HHMMSS.json`（含全部 7 设备：有采样写指标，离线/未接入写 `seen:false` + 近 30 条历史）到玩客云 `filehub:/devices/console/`；回读校验 |


### 交互打磨 v2（2026-12-16）

- **安卓返回手势**（History API）：设备详情 `pushState(#device)` → 系统返回/返回按钮回到上一级 Tab（首页或设备 Tab）并恢复滚动位置；动作/功率确认 Sheet `pushState(#sheet)` → 返回关闭并留在详情；取消/确认后无悬空历史条目；Tab 切换不入栈；启动时无条件 `replaceState` 根状态（防止 #device/#sheet 刷新后历史错位）。
- **WU 详情「CPU 功率调节」卡**（复用既有 PerfHub 设计，`<home>\bin\perfhub`）：状态 4 格（上限 AC/DC、实际频率、负载、可用内存）+ 夜间控制器/临时覆盖/夜间计划；滑块 20-100 步进 5（值气泡/填充色/28px 拇指）、预设 100/70/50/45、时长 10/30/60/240/1440 分钟或 0=直到清除、应用/清除（均走确认 Sheet + 审计）。
- **后端复用**：`perfhub_client.py` 优先调 PerfHub `POST /api/cap`（X-Key 头）；仅「连接级失败」回退 `powercfg PROCTHROTTLEMAX AC/DC` + 写 `nightmode/state/manual_cap.json`；HTTP 4xx/5xx/超时不降级。回读用 `powercfg` 直查（不信任 PerfHub 异步缓存）；清除覆盖时控制器运行中只删文件由其 20s 收敛，控制器未运行才恢复 100%；`status()` 2s 缓存 + 本地兜底（PerfHub 掉线返回 `perfhub_online:false` + 本机读数）。
- **约束**：`wu.cpu_cap_set` 参数 cap∈20..100 步进 5、minutes∈{0,10,30,60,240,1440}（0=直到清除，写远期 until_ms）；写动作 confirm 回显 + 冷却 5s + `Sec-Fetch-Site: cross-site` 拒绝 + 只读降级开关生效；日间控制器未运行时 UI 明示"到期不会自动恢复，需手动清除"。


### 全面检验与打磨 v3（2026-12-16 23:30–24:00）
- 新增三个自动化全面检验脚本：`scripts/audit_api.py`（52 项：鉴权/权限/state/指标/只读动作/动作闸门/CPU 限频闭环/任务/云端回读）、`scripts/audit_ui.py`（26 项：PWA 资源+SW、7 设备详情、监控空态/叠加/时间窗、任务取消/提交、触控尺寸、console、三套回归）、`scripts/audit_ops.py`（17 项：文件/文档一致/密钥不泄漏/策略/DB/日志/端口/tailscale/内存/快照回读/SW 缓存）。
- 本轮修复：① 夜间控制器存活时清除限频改为立即回写当前计划档位（不再依赖 20s/300s 重放，实测 70%→100% ≤1s）；② `sw.js` 改 network-first + 缓存 v2（防客户端滞留旧 JS/CSS）；③ 监控无指标设备（如 onecloud）显示空态提示；④ 任务卡新增取消按钮（queued/running）；⑤ 筛选/预设 chip 统一 44px 触控；⑥ 云快照覆盖全部 7 设备（离线标 `seen:false`）；⑦ Qwen4 控制台探测 timeout 13s，区分"网关在线/上游离线(MSI)"；⑧ 检验/回归脚本夜间窗口适配。
- 最终：API 52/52、OPS 17/17、UI 26/26（合计 95/95）；混元报告 `evidence/audit-api-ops-hunyuan.md`、`evidence/audit-ui-hunyuan.md`，任务清单 `evidence/FULL-AUDIT-TASKLIST.md`。

## 3. 设备覆盖（2026-12-16 实测）

| 设备 | 通道 | 当前能采集 | 可控制动作 |
|---|---|---|---|
| WU 主机 | 本机 psutil + PowerShell + PerfHub 状态 | CPU/内存/磁盘/ACPI 温度/核显占用/负载/实际频率/上限/临时覆盖 | CPU 功率调节滑块 20-100% 步进5 + 预设 100/70/50/45 + 时长 10/30/60/240/1440 分钟或 0=直到清除 + 应用/清除（复用 PerfHub /api/cap 与 manual_cap.json，回退 powercfg）；状态卡（上限 AC/DC、实际频率、负载、可用内存、夜间控制器/覆盖/夜间计划）；限频状态、开启/停止夜间限频、立即采集、立即云同步 |
| MSI 台机 | SSH `desktop-direct`（<lan-ip>）+ nvidia-smi | CPU/内存/GPU 占用/GPU 温度/显存/磁盘 | WOL（经 `wol_send.py` 闸门，23:00-06:40 禁开，退出码 2）、关机（危险长按） |
| <phone>（<site-b>） | tailnet SSH 8022 + 玩客云 5 分钟心跳 | CPU/内存/温度/负载/电量/服务/云端心跳 | 刷新心跳（**禁令：严禁 reboot/poweroff/fastboot，无相关按钮**） |
| <pi-node> | SSH + 本机 `node_agent.py`（systemd 待固化） | CPU/内存/温度/磁盘/负载；push 上报 | SSH 探测、继电器服务状态、重启（危险长按） |
| 玩客云 | HTTP（:8097 filehub / :9091 网关） | 网关/filehub 存活 + filehub 设备上传计数（无 SSH 凭据，CPU/内存待接 node_agent） | 网络探测 |
| <site-b>电脑 | tailnet（<ts-ip>）在线 + TCP22 开放 | 仅在线状态（缺 SSH 凭据） | Tailnet 探测 |
| Pad8Pro | 待接入 | 离线占位 | 待部署 node_agent + tailnet/Termux 后接入（见 docs/DEVICE-ONBOARDING.md） |

## 4. 算力统一分配（WU 只做调度/中转）

- 数据表 `jobs` + `workers`；SQLite 租约队列：领取 `POST /api/v1/worker/claim`（平台原子 claim）、心跳续租 60s、超时自动重派、失败重试、`idempotency_key` 幂等。
- 两类 worker：
  1. **设备侧 node_agent（pull 模式，推荐）**：`node_agent.py`（纯 stdlib）部署在 Pi/<phone>/<pad>/玩客云/<site-b>；自己上报指标 + 领取并执行任务。Pi 已部署并在跑（`pi-agent`，实测领取并完成 UI 提交任务）。
  2. **WU relay（兜底）**：无在线节点 worker 时，WU 用 SSH 把任务中转到目标设备（target=pi/phone/msi/wu），实测 Pi 端到端 queued→running→done。
- 调度让位规则：某目标已有在线节点 worker 声明该能力（如 `pi`），relay 自动不抢，节点离线时 relay 兜底。
- ZCode 会话一键派发：`python <home>\bin\zongkongtai\dispatch.py run --target pi --title "标题" --script-file job.sh`（提交+轮询+回传 stdout；`--target any|pi|phone|msi|wu`），细节见 skill `zongkongtai-console` §算力派发。
- 夜间模式：WU 只做调度/中转与轻采集；重任务默认派 Pi/<phone>/<pad>，WU 本地只跑控制面。

## 5. 目录

```
<home>\bin\zongkongtai\
├─ app.py                FastAPI hub（REST/静态/线程/relay）
├─ config.py             配置/设备目录/路径
├─ db.py                 SQLite（samples/jobs/workers/audit/kv）
├─ actions.py            动作注册表 + 闸门 + 审计
├─ collectors/           wu.py（本机）remote.py（MSI/Pi/<phone>/玩客云/tailscale）
├─ cloud_sync.py         玩客云 filehub 汇总
├─ node_agent.py         通用节点代理（Linux/Termux/proot）
├─ static/               index.html(混元) style.css(混元) app.js echarts.min.js manifest sw icons
├─ scripts/              start_console.cmd / .vbs / ui_smoke.py / ui_interact.py
├─ data/                 console.db / tokens / cloud_history.jsonl / server.log
└─ docs/                 API.md / DEVICE-ONBOARDING.md / ACCEPTANCE.md
```

## 6. 运维

- 启动：`python <home>\bin\zongkongtai\app.py` 或 `scripts\start_console.cmd`；计划任务 `Zongkongtai_Hub`（登录自启，见 docs/ACCEPTANCE.md）
- tailscale serve：`tailscale serve --bg --https=10003 http://127.0.0.1:18820`（已配置，tailnet 内生效）
- 只读降级：设置环境变量 `CONSOLE_WRITE_ENABLED=0` 重启 → 所有控制动作/任务提交/领取返回 403
- 端口：仅监听 127.0.0.1:18820，对外只经 tailscale serve HTTPS（不暴露公网、不改防火墙）
- 日志：`data/server.log`；审计：SQLite `audit` 表 + `/api/v1/audit`
- node_agent（Pi 示例）：见 docs/DEVICE-ONBOARDING.md
- 关闭 Pi 上的 node_agent：`ssh <pi-node> "kill $(cat ~/zongkongtai/agent.pid)"`

## 7. 已知限制 / 下一步

- 玩客云无 SSH 凭据 → 仅 HTTP 探测；CPU/内存需部署 node_agent（Docker 容器或宿主机）。
- <site-b>电脑缺 SSH 凭据（用户 <site-b-user>）；补公钥后可接指标与控制。
- Pad8Pro 未在线：需装 Termux/保持 proot、接入 tailnet、部署 node_agent。
- WU CPU 温度为 ACPI 热区（27.9°C 左右）非 CPU 封装温度；封装温度需 LHM+PawnIO 提权（夜间控制器运行时可读）。
- <phone> SSH 偶发抖动（16:7? 实测 12:28 连通、12:36 超时、12:42 连通）：采集失败时自动退回玩客云心跳保活，不误判离线。
- 云端汇总按 5 分钟文件快照（filehub 同名不覆盖，故文件名带时间戳）；长期归档可加每小时聚合/清理脚本。
