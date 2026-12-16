# 技术分享物料与彩排清单

配套文档：[tech-sharing-plan.md](./tech-sharing-plan.md)、[defense-plan.md](./defense-plan.md)

> 本清单用于 60 分钟技术分享彩排；期末答辩按评分表要求控制在 30 分钟，流程以 [defense-plan.md](./defense-plan.md) 为准。
>
> 演示入口：C 端 `https://localhost:8443`、管理端 `https://localhost:8444`（首次访问点「高级 → 继续前往」接受自签证书）。下面脚本里的 `http://localhost:8080` 是 HTTP 回退入口，保留它是为了让 PowerShell 脚本免证书校验直接跑通；两者访问的是同一套服务。

## 一、使用方式

1. 分享前一天按「物料准备」逐项打勾。
2. 环境启动后先跑 `check-env.ps1`，全部 pass 再进入彩排。
3. 跑 `demo-data.ps1` 生成彩排行程，记下输出的 trip id。
4. 按「彩排流程」完整走两轮：第一轮查问题，第二轮卡时间。

脚本目录：`docs/rehearsal/`

```powershell
# 1. 启动整套环境
cd deploy
docker compose up -d --build

# 2. 环境自检（默认检查 HTTP 回退入口 http://localhost:8080；浏览器演示走 https://localhost:8443）
powershell -NoProfile -ExecutionPolicy Bypass -File ..\docs\rehearsal\check-env.ps1 -BaseUrl http://localhost:8080 -TripId 1

# 3. 生成彩排数据
powershell -NoProfile -ExecutionPolicy Bypass -File ..\docs\rehearsal\demo-data.ps1 -BaseUrl http://localhost:8080
```

## 二、物料准备

| 物料 | 负责人 | 完成标准 | 状态 |
|---|---|---|---|
| docker desktop 已启动 | 同学一 | `docker info` 能返回版本号 | [ ] |
| 整套服务已启动 | 同学一 | `docker compose ps` 中 mysql、backend、frontend 均为 running | [ ] |
| 数据库初始化完成 | 同学一 | 演示账号 `wx_openid_demo_0001` 能登录，能看到预置云南行程 | [ ] |
| 环境自检通过 | 同学一 | `check-env.ps1` 无 fail 项 | [ ] |
| 彩排行程已生成 | 同学二 | `demo-data.ps1` 输出两个彩排 trip id，并生成 `demo-ids.json` | [ ] |
| 20mb 演示文件 | 同学一 | 文件存在且可上传、可下载 | [ ] |
| 备用截图 6 张 | 同学四 | 见下方截图清单，存放在手机或桌面 | [ ] |
| 幻灯片 4 份 | 全员 | 每人 4 到 6 页，含一页代码、一页演示步骤 | [ ] |
| 三个终端窗口 | 同学一 | 后端日志、前端页面、curl 各一个 | [ ] |
| 浏览器准备 | 同学四 | chrome 正常窗口 + 无痕窗口各一个，禁用 vpn/代理 | [ ] |
| 端口检查 | 同学一 | 8080、8000、3306 未被其他程序占用 | [ ] |
| 计时器 | 同学四 | 手机倒计时，按 13/14/12/11 分钟分段 | [ ] |

### 演示账号

- 账号标识：`wx_openid_demo_0001`
- 昵称：`小旅`
- 说明：无需密码，登录即进入；数据库初始化脚本已为它准备一条「成都出发 云南 5 天 4 晚」行程和一个会话。
- 彩排账号也可使用 `demo-rehearsal`，但预置行程只在 `wx_openid_demo_0001` 下。

### 20mb 演示文件

```powershell
$file = Join-Path $env:TEMP "demo-20mb.bin"
$bytes = New-Object byte[] (20MB)
[IO.File]::WriteAllBytes($file, $bytes)
Write-Host $file
```

### 备用截图清单

1. `/health` 返回 `cache.entries`、`hits`、`hit_rate`。
2. 开发者工具 network 中 `/api/v1` 请求走 8080，且回复逐段出现。
3. `index.html` 的 `Cache-Control: no-cache` 与 `/assets/*.js` 的 `immutable`。
4. 导出记录从「生成中」变为「成功」。
5. 连点登录时按钮置灰，network 只有一条登录请求。
6. 20mb 文件下载完成，或 Range 请求返回 206。

## 三、彩排流程

### 第一轮：功能正确性（约 30 分钟）

| 顺序 | 负责人 | 操作 | 预期结果 | 状态 |
|---|---|---|---|---|
| 1 | 同学一 | 浏览器访问 `http://localhost:8080/health` | 返回 `status: ok`，`cache.entries > 0` | [ ] |
| 2 | 同学一 | 登录后新建会话，发送「成都出发去大理玩5天，2个人，预算8000元」 | 回复逐段出现，network 有 `/messages/stream` | [ ] |
| 3 | 同学一 | 无痕窗口首次打开首页，再刷新 | 首次 assets 200，刷新后 assets 显示 memory/disk cache | [ ] |
| 4 | 同学二 | 导出 pdf，打开 `/static/` 下的文件 | 文件可打开，响应来自 nginx | [ ] |
| 5 | 同学一 | 上传 20mb 文件并下载 | 下载成功，进度正常，可断点续传 | [ ] |
| 6 | 同学二 | 连续点击导出 pdf、长图 | 接口立即返回，记录先显示生成中，后变成功 | [ ] |
| 7 | 同学二 | 打开 `/docs` 中的导出详情接口，查询任务 | `status` 由 1 变 2 或 3 | [ ] |
| 8 | 同学三 | 连续请求两次 `/api/v1/resources/cities` | `/health` 的 hits 增加，hit_rate 上升 | [ ] |
| 9 | 同学三 | 查看后端启动日志 | 出现 `resource cache preheated` | [ ] |
| 10 | 同学四 | 快速连点登录按钮 5 次 | 按钮立即置灰，network 只有一条 `/users/login` | [ ] |
| 11 | 同学四 | 完整走登录、生成、编辑、导出、打开文件 | 全流程无报错 | [ ] |

### 第二轮：卡时间（约 20 分钟）

| 时间段 | 负责人 | 必须完成的动作 | 状态 |
|---|---|---|---|
| 0 到 3 分钟 | 同学四 | 开场，说明为什么选异步与预热场景 | [ ] |
| 3 到 16 分钟 | 同学一 | 讲反向代理与动静分离，演示 sse、缓存头与文件下载 | [ ] |
| 16 到 30 分钟 | 同学二 | 讲异步导出与任务状态，演示导出轮询 | [ ] |
| 30 到 42 分钟 | 同学三 | 讲消息队列进阶与缓存预热，演示 `/health` | [ ] |
| 42 到 53 分钟 | 同学四 | 讲前端联调与防抖，演示连点登录与完整流程 | [ ] |
| 53 到 60 分钟 | 全员 | 答疑与总结 | [ ] |

## 四、现场演示命令

### 1. 环境与代理

```powershell
# 服务状态
docker compose ps

# 直连后端
curl.exe -s http://localhost:8000/health

# 经 nginx 反向代理
curl.exe -s http://localhost:8080/health
curl.exe -s http://localhost:8080/api/v1/resources/cities
```

### 2. 静态缓存

```powershell
# 入口 html 应为 no-cache
curl.exe -I http://localhost:8080/index.html

# 需要替换为实际 assets 文件名，应为 immutable
curl.exe -I http://localhost:8080/assets/index-xxxx.js
```

### 3. 异步导出

```powershell
$base = "http://localhost:8080/api/v1"
$tripId = 1

# 创建任务，立即返回 status=1
$body = @{ format = "PDF" } | ConvertTo-Json
$created = Invoke-RestMethod -Method Post -Uri "$base/trips/$tripId/exports" -ContentType "application/json" -Body $body
$created

# 轮询任务，直到 status 变为 2 或 3
Invoke-RestMethod -Uri "$base/trips/$tripId/exports/$($created.id)"
```

### 4. 缓存预热

```powershell
# 查看缓存指标
curl.exe -s http://localhost:8080/health

# 连续请求，观察 hits 与 hit_rate
curl.exe -s http://localhost:8080/api/v1/resources/cities
curl.exe -s http://localhost:8080/api/v1/resources/cities
```

## 五、应急处理

| 问题 | 现场处理 |
|---|---|
| docker 未启动 | 打开 docker desktop，等状态变绿后重新 `docker compose up -d` |
| 8080 被占用 | `netstat -ano | findstr :8080` 找到进程；或在 compose 中临时改为 8081:80 |
| 页面刷新 404 | 确认 nginx 的 `try_files $uri $uri/ /index.html` 生效 |
| sse 不逐段输出 | 检查 `/api/` 是否配置 `proxy_buffering off`；临时改用非流式 `/messages` |
| 导出一直停在 status 1 | 看后端日志；临时改用 `WECHAT_ARTICLE` 格式，它不依赖 pdf 渲染 |
| 导出 status 3 | 打开记录里的 `fail_reason`，切换到其他格式继续演示 |
| `/static/` 打开 404 | 确认 `export-data` 卷已挂载；临时改开 `http://localhost:8000/static/...` |
| `/health` 的 cache entries 为 0 | 确认数据库已初始化，重启 backend 触发预热，再请求一次 |
| 登录后看不到预置云南行程 | mysql 卷可能是旧的；演示前执行 `docker compose down -v` 后重新 `up`（会清空本地演示数据） |
| `demo-data.ps1` 无法执行 | 用 `powershell -NoProfile -ExecutionPolicy Bypass -File` 方式运行，避免执行策略拦截 |
| 登录按钮没有置灰 | 强制刷新页面，确认加载的是最新前端构建 |
| 网络慢或代理干扰 | 关闭 vpn/代理，统一使用 localhost |

## 六、彩排记录

| 轮次 | 日期 | 参与人 | 通过项 | 遗留问题 | 负责人 | 状态 |
|---|---|---|---|---|---|---|
| 第一轮 |  |  |  |  |  |  |
| 第二轮 |  |  |  |  |  |  |

## 七、完成标准

- `check-env.ps1` 全部 pass。
- `demo-data.ps1` 成功创建两个彩排行程。
- 四人各自至少完整讲一遍自己的代码片段。
- 现场完整流程可在 60 分钟内走完，且不依赖临场造数据。
- 至少准备 6 张备用截图，断网或环境异常时可直接切换。
