# 总控台 API（v1）

Base URL（tailnet，手机/其他设备）：`https://wu-<pi-node>.<tailnet>.ts.net:10003`
本机：`http://127.0.0.1:18820`

鉴权：`Authorization: Bearer <token>`
- admin token：`data/admin.token`，scopes = read, control, job:submit, job:work, ingest, export
- worker token：`data/worker.token`（给设备 `node_agent.py`），scopes = read, job:work, ingest
- **tailnet 免登录**：经受信 tailscale serve 反代（带 `Tailscale-User-Login` 等身份头）的请求自动视作 admin（6 scopes）。本机 127.0.0.1 直连仍严格按 token/scope 校验：无 token → 401；scope 不足 → 403。`CONSOLE_TRUST_TAILNET=0` 可关闭免登录。
- `GET /api/v1/bootstrap`：受信 tailnet 请求返回 `{ok,mode:"tailnet",token,scopes}`；本机直连 403。
- `GET /api/v1/whoami`：调试（client/host/tailnet_trusted/tailscale_headers，不含令牌）
- 所有写操作需 `confirm == action_id` 回显（防误触）+ 冷却 + 审计；`CONSOLE_WRITE_ENABLED=0` 时全部 403（只读降级）

> 中文 body 注意：Git Bash 下 curl 直接 `-d '{"title":"中文"}'` 会被转成 GBK → 400/500。请把 JSON 写 UTF-8 文件再 `--data-binary @file`（或用 Python/requests）。

## 1. 读

### GET /health （免鉴权）
```json
{"ok":true,"service":"zongkongtai","version":"1.0.0","ts":1797395960,"write_enabled":true}
```

### GET /api/v1/state
一次返回全部前端所需：`summary / devices[7] / alerts / consoles / policy / cloud / tasks / tailscale / audit`。
`devices[].actions[]` 含 `id/label/kind(read|control|danger|note)/disabled/reason/desc`。
`policy.wol` 来自 `power_policy.py` 唯一真源（`allowed/reason/window`）。

### GET /api/v1/metrics?device=<wu|msi|phone|pi|onecloud|bhouse|pad8>&window=1h|24h|7d|30m
返回 `{device,window,bucket_s,now,ts:[...],series:{cpu,mem_pct,mem_used,temp,gpu,gpu_temp}}`。
1h 原始点；24h 按 60s 聚合；7d 按 600s 聚合。

### GET /api/v1/metrics/export?since_ts=<unix>&limit=5000 （scope: export）
给玩客云/外部拉取器的增量导出（`ts > since_ts` 升序）。

### GET /api/v1/jobs?limit=50  /  GET /api/v1/jobs/{id}
任务列表/详情（含 `result.stdout/stderr/exit_code/extra.executed_on`）。

### GET /api/v1/audit?limit=30
最近审计（intent/outcome 两行）。

## 2. 控制动作

`POST /api/v1/actions/{action_id}`，body：`{"confirm":"<action_id>","reason":"..."}`
- 仅 `kind=read` 的动作可省略 confirm；`control/danger` 必须 `confirm == action_id`，否则 `{"ok":false,"message":"缺少确认回显..."}`。
- 危险动作（`msi.shutdown`、`pi.reboot`）前端需长按 1.2s；<phone> 无任何重启/关机动作（硬禁令）。

| action_id | 设备 | 类型 | 说明 |
|---|---|---|---|
| wu.night_status | wu | read | `night_cpu_ctl.ps1 -Action status` |
| GET /api/v1/perfhub/status | wu | read | 独立 GET 端点：PerfHub 实时状态（2s 缓存，掉线本地兜底） |
| wu.cpu_cap_status | wu | read | 查询处理器最大状态 `PROCTHROTTLEMAX`（AC/DC %）+ PerfHub 状态 |
| wu.perf_status | wu | read | 读取 PerfHub（实际频率/上限/临时覆盖/夜间计划/控制器，掉线时本机兜底 `perfhub_online:false`） |
| wu.cpu_cap_set | wu | control | 参数 `{"params":{"cap":70,"minutes":10}}`：cap∈20..100 步进5，minutes∈0/10/30/60/240/1440（0=直到清除，写远期 until_ms；1440=24h）；经 PerfHub `/api/cap`（连接级失败回退 powercfg+manual_cap.json）并回读校验 |
| wu.cpu_cap_clear | wu | control | 清除临时覆盖并按当前计划档位（power_policy phases；窗口外 100%）立即回写 powercfg，回读校验（控制器运行中同样回写） |
| wu.night_start | wu | control | 后台启动夜间限频控制器（窗口外自动退出） |
| wu.night_stop | wu | control | 停止并恢复原电源设置 |
| wu.collect_now | wu | read | 立即采集 WU 指标 |
| wu.cloud_sync_now | wu | read | 立即上传快照到玩客云并回读校验 |
| msi.wol | msi | control | 调 `wol_send.py 2C:F0:5D:83:26:1E <lan-ip>`；23:00-06:40 窗口内 exit 2 → ok=false（本模块零魔术包代码） |
| msi.shutdown | msi | danger | `ssh desktop-direct "shutdown /s /f /t 5"` |
| phone.refresh | phone | read | 读玩客云 `/devices/phone/status.json` |
| pi.ping | pi | read | `ssh <pi-node> hostname; uptime` |
| pi.relay_status | pi | read | `systemctl is-active power-relay` + :8337 |
| pi.reboot | pi | danger | `ssh <pi-node>` 重启（sudo -n rebound 或 reboot） |
| onecloud.check | onecloud | read | HTTP 探测 :9091 + filehub |
| bhouse.probe | bhouse | read | tailscale 在线 + TCP 22 |

兼容入口：`POST /api/v1/cloud/sync`（scope: control）= 立即云同步。

## 3. 算力任务（统一调度）

### 提交：POST /api/v1/jobs （scope: job:submit）
```json
{"title":"Pi 压测","target":"pi","script":"uname -a; uptime; echo ok","timeout_s":60,"idempotency_key":"optional-key"}
```
- `target`: `any`（任意在线算力，优先 Pi）/ `pi` / `phone` / `msi` / `wu`（pad8 预留给节点代理）
- `script`: shell 脚本（msi/wu 目标由 relay 走 PowerShell；pi/phone/节点代理走 sh）
- 返回 `{job:{id,status:"queued",...}}`；同 `idempotency_key` 重复提交返回原任务（`duplicate:true`）

### 取消：POST /api/v1/jobs/{id}/cancel

### 节点代理接口（scope: job:work）
- `POST /api/v1/worker/claim` `{"worker_id":"pi-agent","caps":["pi","linux","compute"]}` → 200 `{"task":{id,title,target,payload,attempts}}` 或 204 无任务
- `POST /api/v1/worker/heartbeat` `{"worker_id":"pi-agent","task_id":"job-...","caps":[...]}` → 续租 60s
- `POST /api/v1/worker/complete` `{"worker_id":"pi-agent","task_id":"job-...","ok":true,"exit_code":0,"stdout":"...","stderr":"","caps":[...],"extra":{"executed_on":"pi"}}`
- 租约过期自动回收重派（最多 3 次）；调度让位：在线节点 worker 声明某目标后，WU relay 不再抢该目标任务，节点离线时 relay 用 SSH 兜底。

### 指标上报：POST /api/v1/ingest （scope: ingest）
```json
{"device":"pad8","ts":1797396000,"metrics":{"cpu":12.5,"mem_used_mb":2000,"mem_total_mb":12000,"temp":38.2,"gpu":null,"gpu_temp":null,"extra":{"note":"node_agent"}}}
```
设备 id 不限于内置 7 个（可用 `pad8`/`pad8pro` 等）；前端默认只展示 config.DEVICES 列表。

## 4. 其他设备调用示例

```bash
HUB=https://wu-<pi-node>.<tailnet>.ts.net:10003
TOK=$(cat <home>/bin/zongkongtai/data/admin.token)

# 查状态
curl -s -H "Authorization: Bearer $TOK" $HUB/api/v1/state | python -m json.tool | head -40

# 提交中文任务（UTF-8 文件）
python - <<'EOF'
import json
open("job.json","w",encoding="utf-8").write(json.dumps({"title":"测试","target":"pi","script":"echo hi"}, ensure_ascii=False))
EOF
curl -s -X POST -H "Authorization: Bearer $TOK" -H "Content-Type: application/json" --data-binary @job.json $HUB/api/v1/jobs

# 设备代理
python3 node_agent.py --hub $HUB --token "$(cat data/worker.token)" --device pad8 --caps pad8,linux,compute
```

## 5. 存量对照（未改动）

- 千问四/Qwen4：健康只读 `http://127.0.0.1:18805/health`；管理台 `https://wu-<pi-node>.<tailnet>.ts.net:10001/`
- 玩客云：统一网关 `http://<ts-ip>:9091/`；filehub `http://<ts-ip>:8097/`；汇总目录 `/devices/console/`
- WU 门户：`http://<ts-ip>/`
- 混元桥：`https://wu-<pi-node>.<tailnet>.ts.net:10002/health`
