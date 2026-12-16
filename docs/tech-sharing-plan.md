# 技术分享安排：nginx 与消息队列

> 可视化执行手册：[tech-sharing-playbook.html](./tech-sharing-playbook/tech-sharing-playbook.html)
>
> 期末答辩按《逻辑十大功能分工》的 A–E 五人主题执行，评分点与 30 分钟流程见 [defense-plan.md](./defense-plan.md)；本页保留原技术分享的四人彩排口径。

## 一、总体安排

- 顺序：休息结束后先讲 nginx，再讲消息队列，最后做前端联调演示与答疑。
- 总时长：约 53 分钟分享 + 7 分钟答疑，共 60 分钟。
- 形式：四人每人负责一个完整主题，都要讲代码并做一段可操作的前端或接口演示，避免只念 ppt。
- 演示环境：`cd deploy && docker compose up -d --build`，C 端 `https://localhost:8443`、管理端 `https://localhost:8444`（HTTP 回退 8080 / 8081），接口文档 `http://localhost:8000/docs`。
- 兜底方案：docker 无法启动时，用 `uvicorn app.main:app --port 8000` + `npm run dev` 本地演示，nginx 部分改用配置文件逐段讲解。

## 二、四人分工总表

| 顺序 | 负责同学 | 主题 | 代码讲解 | 现场演示 | 时长 |
|---|---|---|---|---|---|
| 1 | 同学一 | nginx 反向代理与动静分离 | `frontend/traveler/nginx.conf` 的 `/api/`、`/assets/`、`/index.html`、`/static/`、`/_files/`，以及 `backend/app/api/conversations.py` 的 sse 接口、`backend/app/api/files.py` 的 `X-Accel-Redirect` | 发消息看流式输出，刷新首页看缓存头，演示导出文件与下载 | 13 分钟 |
| 2 | 同学二 | 消息队列基础与异步导出 | `backend/app/export/tasks.py`、`backend/app/export/service.py`、`backend/app/api/trips.py` | 连续触发导出，展示任务状态从 1 到 2 的轮询过程 | 14 分钟 |
| 3 | 同学三 | 消息队列进阶与资源预热 | `backend/app/common/cache.py`、`backend/app/api/resources.py` 的 `preheat_resources`、`backend/app/main.py` 的 lifespan | 调用 `/health` 看缓存指标，连续请求城市接口 | 12 分钟 |
| 4 | 同学四 | 开场、前端联调与防重复提交 | `frontend/traveler/src/App.vue` 的 `handleLoginSubmit`、`waitForExport`、`exportTrip`，`src/api/client.ts` | 连点登录、导出轮询、完整流程串讲与收尾 | 11 分钟 + 开场/答疑 |

## 三、逐人讲解与演示脚本

### 同学一：nginx 反向代理与动静分离

讲解内容：

1. 浏览器只访问 `https://localhost:8443`（TLS 终止在 nginx），`/api/` 请求由 nginx 转发到 `http://backend:8000`；HTTP 8080 仍保留为回退入口。
2. `proxy_set_header` 为什么要带 `Host`、`X-Real-IP`、`X-Forwarded-For`、`X-Forwarded-Proto`。
3. sse 为什么必须关闭缓冲：`proxy_buffering off`、`proxy_request_buffering off`，否则前端只能等整段文本生成完才显示。
4. `proxy_read_timeout 3600s` 解决长连接被 nginx 提前断开的问题。
5. 动静分离的目标：html、js、css、图片由 nginx 直接返回，只有 `/api/` 动态请求才进入 python。
6. `/assets/` 下是 vite 构建产物，文件名带 hash，使用 `expires 1y` 与 `immutable` 做长缓存；`index.html` 必须 `no-cache`。
7. `gzip` 压缩文本资源，减少首屏体积。
8. 导出文件与用户文件：`/static/` 直接读只读卷，`/_files/` 使用 `internal` + `X-Accel-Redirect`，由 nginx `sendfile` 零拷贝发送，python 不再搬运字节。
9. `deploy/docker-compose.yml` 中 `file-data`、`export-data` 两个只读卷的作用。

代码位置：

- `frontend/traveler/nginx.conf`：`/api/`、`/assets/`、`/index.html`、`/static/`、`/_files/`
- `backend/app/api/conversations.py`：`send_message_stream` 返回 `text/event-stream`
- `backend/app/api/files.py`：`settings.nginx_accel` 分支
- `deploy/docker-compose.yml`：前端只读卷挂载

演示步骤：

1. 打开 `https://localhost:8443`（首次访问点「高级 → 继续前往」接受自签证书），登录后发送一句「从杭州出发去云南玩 5 天，2 个人，预算 8000 元」。
2. 打开开发者工具 network，确认请求地址是 `https://localhost:8443/api/v1/...`，状态 200，回复逐段出现；聊天 WebSocket 是 `wss://`。
3. 执行 `docker exec travel-frontend nginx -T`，指出反向代理、443 TLS 与静态资源配置都在容器里。
4. 刷新首页，指出 `index.html` 是 `no-cache`，`assets/` 下文件是长缓存。
5. 导出 pdf，打开 `/static/xxx.pdf`，说明文件由 nginx 直接返回；再下载一个已上传文件，说明 `X-Accel-Redirect`。
6. 可选：`curl.exe -k -I https://localhost:8443/assets/<某个文件>` 展示 `cache-control` 与 `gzip`。

### 同学二：消息队列基础与异步导出

讲解内容：

1. 为什么导出要异步：pdf、长图渲染耗时，同步接口会占用请求线程，用户只能干等。
2. 当前实现的「轻量消息队列」：接口只落库并提交任务，线程池消费，前端轮询任务状态。
3. 任务状态机：1 生成中、2 成功、3 失败；后台线程使用独立数据库会话，避免跨线程复用 session。
4. 和真正消息队列的对应关系：生产者是 `create_export`，消息是导出任务 id，消费者是 `run_export_task`，ack 是状态更新为 2 或 3。
5. 当前方案的边界：进程内线程池，重启会丢未完成任务；生产环境应换成 redis stream、rabbitmq 或 kafka。

代码位置：

- `backend/app/export/tasks.py`：线程池与任务提交
- `backend/app/export/service.py`：`create_export`、`run_export_task`、`serialize_export`
- `backend/app/api/trips.py`：创建导出、查询导出详情两个接口

演示步骤：

1. 在行程页连续点击「导出 pdf」和「长图」，指出接口立即返回，不阻塞页面。
2. 用 `curl` 创建导出，记录返回的 id 与 `status: 1`。
3. 轮询 `GET /api/v1/trips/{trip_id}/exports/{export_id}`，展示状态变为 2。
4. 打开导出记录，指出前端会展示「生成中 / 成功 / 失败」。

### 同学三：消息队列进阶与资源预热

讲解内容：

1. 消息队列四个关键词：削峰、异步、解耦、最终一致。
2. 延时任务与死信：例如「导出失败重试 3 次后进入死信队列」，以及抢购场景的「延时关单回库存」。
3. 可靠投递：生产者确认、消费者手动 ack、幂等消费、失败重试。
4. 本项目的预热场景：城市、行程风格、热门城市景点与酒店是读多写少数据，启动时预热到 Redis（Redis 不可用时降级为进程内缓存）。
5. 缓存三问：什么时候加载、什么时候失效、缓存击穿怎么办。当前用 Redis + 5 分钟 ttl，`/health` 暴露命中率；生产可加互斥重建。
6. 如果把异步导出换成消息队列：`create_export` 发送消息，独立 worker 消费，状态写回数据库，前端仍轮询同一个详情接口，前端无需改动。

代码位置：

- `backend/app/common/redis_client.py`：Redis 客户端、TTL 缓存、命中率统计、内存降级
- `backend/app/api/resources.py`：`preheat_resources`、各资源接口的缓存读取
- `backend/app/main.py`：启动时预热、`/health` 输出 `cache` 指标

演示步骤：

1. 启动后端，观察日志中的 `resource cache preheated`。
2. 请求 `GET /health`，指出 `cache.entries`、`hits`、`misses`、`hit_rate`。
3. 连续请求两次 `GET /api/v1/resources/cities`，对比耗时或看命中率上升。
4. 讲解「如果数据更新，5 分钟后自动失效；需要立即生效时调用清理函数或改用 redis 删除 key」。

### 同学四：开场、前端联调与防重复提交

讲解内容：

1. 开场（0–3 分钟）：项目没有抢购类业务，所以选场景 b；今天按「登录 → 生成 → 编辑 → 导出 → 打开文件」一条主线讲。
2. 登录防抖：点击后 `loggingIn = true` 让按钮立即置灰，提交动作进入 300ms 防抖队列，连续点击只保留一次请求。
3. 异步导出前端配合：创建任务后每 600 毫秒轮询一次，最多 20 秒，超时给出明确提示。
4. 浏览器弹窗拦截：在点击的同步阶段先 `window.open` 占位，任务成功后再跳转，失败则关闭空白页。
5. 错误处理：接口失败、任务失败、轮询超时分别提示，不让页面卡死。
6. 联调顺序：登录 → 新建会话 → 生成行程 → 编辑 → 导出 → 查看导出记录。
7. 收尾（最后 1 分钟）：nginx 接住请求，异步任务挪走耗时工作，缓存减少重复计算，防抖挡住无效操作。

代码位置：

- `frontend/traveler/src/App.vue`：`handleLoginSubmit`、`loginRequest`、`waitForExport`、`exportTrip`
- `frontend/traveler/src/utils/debounce.ts`：通用尾触发防抖函数
- `frontend/traveler/src/api/client.ts`：`createExport`、`getExport`、`listExports`

演示步骤：

1. 开场用 1 页说明为什么选场景 b，并展示今天的一条主线。
2. 在登录页快速连点「进入规划空间」，开发者工具 network 中只出现一次 `/users/login` 请求。
3. 生成一份行程，点击导出，展示按钮置灰、提示「导出任务已提交」、随后自动打开文件。
4. 展示导出记录中的状态变化与失败原因字段。
5. 用 60 秒串讲完整业务流程，最后用一句话总结并进入答疑。

## 四、时间表

| 时间 | 内容 | 负责人 |
|---|---|---|
| 00:00 - 00:03 | 开场：为什么选异步与预热场景 | 同学四 |
| 00:03 - 00:16 | nginx 反向代理与动静分离 | 同学一 |
| 00:16 - 00:30 | 消息队列基础与异步导出 | 同学二 |
| 00:30 - 00:42 | 消息队列进阶与资源预热 | 同学三 |
| 00:42 - 00:53 | 前端联调与完整流程演示 | 同学四 |
| 00:53 - 01:00 | 答疑与总结 | 全员 |

## 五、物料与彩排清单

详细可执行版见 [rehearsal-checklist.md](./rehearsal-checklist.md)，配套脚本在 `docs/rehearsal/`。

- 演示数据：数据库初始化脚本自带账号 `wx_openid_demo_0001` 和云南示例行程；再运行 `demo-data.ps1` 生成大理、丽江两条彩排行程，避免现场造数据。
- 环境自检：运行 `check-env.ps1`，确认 nginx、接口、缓存头、异步导出全部通过。
- 演示文件：准备一个 20mb 左右的测试文件用于下载演示。
- 终端窗口：提前开好后端日志、前端页面、`curl` 三个窗口。
- 备用截图：nginx 缓存头、`/health` 缓存指标、导出状态变化、登录防抖、sse 输出、文件下载，共 6 张，防止现场网络或 docker 异常。
- 彩排至少两遍：第一轮查功能问题，第二轮卡时间；重点确认 sse 逐段输出、导出成功、`/static/` 可打开、登录连点只发一次请求。
- 每人的幻灯片控制在 4 到 6 页，必须包含一页代码截图和一页演示步骤。

## 六、验收标准

- 听众能说清反向代理与动静分离的区别，并能指出配置中的对应段落。
- 听众能说清异步导出的生产者、消费者、任务状态与失败重试位置。
- 听众能说清缓存预热的收益与失效策略。
- 现场完整走通「登录 → 生成行程 → 编辑 → 异步导出 → 打开文件」流程。
- 四人都有代码讲解与演示动作，不出现一人包场。
