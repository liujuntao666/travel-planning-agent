# 期末答辩执行方案（评分表 + 十大主题 A–E 分工）

> 依据上传的《软件工程》期末答辩评分标准（2024 级）：整体设计 20 分、系统部署 10 分、技术答辩 70 分，答辩总时长 30 分钟。
>
> 分工依据《逻辑十大功能分工》：A–E 沿用原功能域编号，每人两个主题，复杂度 14–15 分；代码归属仍按原功能域执行。
>
> 十项技术答辩全覆盖的可打印分工页：[technical-defense-division.html](./technical-defense-division.html)。

## 一、评分表要点

### 整体设计（20 分，小组）

- 前后端分离或微服务架构。
- 成熟框架：前端 Vue/React，后端 Spring Boot/MyBatis，Redis，日志框架，权限框架，ES，消息队列，nginx 动静分离。
- 安全性设计：RBAC + 常见应用安全控制。
- 业务功能稳定，重点业务与亮点技术可演示。

### 系统部署（10 分，小组）

- Docker 干净环境完成部署。
- 现场演示初始化登录配置，重点包括 nginx 负载均衡、动静分离、代理策略。
- 提供可一键运行的镜像文件。

### 技术答辩（70 分，个人）

老师围绕以下指标抽 2～5 个提问，按个人打分：

项目搭建与数据持久化、RBAC 权限控制、内存数据库 Redis、数据大屏与实时推荐、日志技术、安全策略、文件分片与断点续传、全文检索、消息队列、实时聊天与 WebSocket。

评分档位：找不到代码 0–10；找到但讲不清 11–42；基本清楚 43–56；完全清楚且熟悉联调 57–70。

### 现场规则

- 30 分钟内完成，组长先讲整体架构并演示功能。
- 不能出现大量无数据窗口。
- 成员自行答辩，其他人不能代答，除非功能相关。
- 每人必须有符合课程设计的工作量。

## 二、项目与评分指标对照

| 评分指标 | 项目现状 | 可指出的证据 | 风险与话术 |
|---|---|---|---|
| 前后端分离 | Vue 3 + FastAPI，nginx 统一入口 | `frontend/traveler`、`backend/app`、`nginx.conf` | 浏览器只访问 8080，`/api/` 转发到后端 |
| 前端框架 | Vue 3 + TypeScript + Vite，双端 | `frontend/traveler`、`frontend/admin` | 满足 |
| 后端框架 | FastAPI + SQLAlchemy 2.0 | `backend/app/main.py`、`models/` | 不是 Spring Boot/MyBatis；强调异步、SSE、自动 OpenAPI、分层与 ORM，属于成熟框架的等价实现 |
| Redis | 权限快照、会话、限流、幂等、资源字典缓存 | `common/redis_client.py`、`common/rbac.py`、`api/resources.py` | 满足热点数据、TTL、分布式公共资源 |
| 日志 | Python logging + trace_id + 滚动文件 + 工具日志 + 审计表 | `common/logging.py`、`common/request_log.py`、`t_tool_call_log`、`t_content_audit_log` | 不是 logback；说明日志分级、链路 ID、审计落库与排障 |
| 权限认证 | 自研 RBAC：JWT + Redis 会话 + 权限快照 | `common/auth.py`、`common/rbac.py`、`api/admin.py` | 不是 Shiro/Security；现场演示 403、角色授权、动态菜单 |
| 消息队列 | Kafka 优先、Redis Stream 兜底的事件流；导出用线程池模拟生产/消费 | `common/event_stream.py`、`common/event_consumer.py`、`export/tasks.py` | 主动说明线程池边界，生产可替换 Kafka/RabbitMQ |
| nginx | 反向代理、动静分离、SSE 关缓冲、文件直出、`least_conn` 上游 | `frontend/traveler/nginx.conf` | 现场演示缓存头、SSE、负载均衡配置 |
| 文件分片 | 初始化、分片偏移写入、断点续传、sha256 秒传、Range 下载 | `api/files.py`、`models/file.py`、`FileUploadPanel.vue` | 重点准备“乱序重组、断点信息存哪、秒传依据” |
| WebSocket | 顾问聊天支持 WS、心跳、seq、离线补投 | `api/chat.py` | C 端主流程用 SSE；WS 作为实时聊天能力讲解 |
| 全文检索 | 未接 ES，使用 SQL 条件检索 | `api/resources.py`、`api/trips.py` | 承认未接 ES；说明数据量、索引与后续替换点 |
| 数据大屏 | 后台经营统计卡片 + ECharts 近 7 天趋势图 | `admin/DashboardPage.vue`、`api/admin.py` | 运营看板而非大屏；讲统计口径与趋势聚合 |
| 安全控制 | RBAC、JWT、密码哈希、幂等、限流、参数校验、ORM 防注入、上传校验 | `common/`、`api/auth.py`、`api/files.py` | 逐项对应 SQL 注入、XSS、越权、上传漏洞 |
| 稳定运行 | 21 项接口测试、覆盖率 73%、ruff、双前端构建、CI | `backend/tests`、`.github/workflows/ci.yml` | 演示前跑一遍，避免现场 bug 降档 |

## 三、A–E 分工总表（原职责不变）

| 成员 | 十大主题 | 原功能域 | 技术答辩类别 | 主要代码 |
|---|---|---|---|---|
| A | 03 实时聊天（8）+ 05 接口与数据（7） | 智能体对话 + 实时聊天 | 实时聊天与 WebSocket；项目搭建与数据持久化；文件分片与断点续传 | `api/chat.py`、`api/conversations.py`、`api/files.py`、`api/*` |
| B | 07 行程规划与智能体（10）+ 08 资源与字典缓存（5） | 行程生成、编辑、版本与导出 | 项目搭建与数据持久化；Redis 资源缓存；全文检索现状 | `agent_core/`、`itinerary/`、`tools/`、`api/resources.py` |
| C | 04 用户行为与标签（6）+ 09 前端双端与交互（9） | 工具网关、资源、用户画像 | 数据大屏与实时推荐；安全策略（前端 XSS/权限展示） | `profile/service.py`、`event_stream.py`、`App.vue`、`DashboardPage.vue` |
| D | 01 项目架构（5）+ 02 登录认证与权限（10） | 认证登录、RBAC、管理后台 | RBAC 权限控制；安全策略；项目架构 | `main.py`、`common/auth.py`、`common/rbac.py`、`api/admin.py` |
| E | 06 消息队列与 Redis（8）+ 10 定时任务与事件流（6） | 基础设施、部署、质量保障 | 消息队列；内存数据库 Redis；日志技术 | `event_stream.py`、`event_consumer.py`、`redis_client.py`、`scheduler.py`、`logging.py` |

### 分工说明

- A–E 与上一份功能域分工一致，不重新编号。
- 每人两个主题，复杂度 14–15 分，极差 1 分。
- 唯一交叉：08 资源主题代码归属仍按功能域归 C，讲解与 07 绑定给 B；答辩时 B 讲资源如何进入行程，C 不重复讲资源代码。
- 07 中的工具网关代码按原功能域仍归 C，但讲解随 07 由 B 主答；C 负责指路，不抢答。
- D 作为组长，负责开场架构、部署与整体设计 20 分、系统部署 10 分，并在最后主持完整演示。

## 四、30 分钟答辩流程

| 时间 | 内容 | 负责人 |
|---|---|---|
| 00:00 - 00:05 | 开场、架构分层、部署拓扑、登录认证与 RBAC 总览 | D（组长） |
| 00:05 - 00:10 | 接口契约、WebSocket 协议、文件分片与断点续传 | A |
| 00:10 - 00:15 | 一句话到行程、工具并发与降级、资源与缓存 | B |
| 00:15 - 00:19 | 用户行为与标签、前端交互、后台趋势图 | C |
| 00:19 - 00:24 | 消息队列、Redis 键空间、定时任务与日志 | E |
| 00:24 - 00:28 | 完整业务演示：登录→生成→编辑→导出→分享→后台 | D 主持，C 操作 |
| 00:28 - 00:30 | 答疑与总结 | 全员 |

如果压缩到 20 分钟：D 2 分钟、A/B/C/E 各 3 分钟、演示 3 分钟、答疑 3 分钟。

## 五、逐人讲解与演示

### D：项目架构、登录认证与权限（组长）

**必须能指出**
- `backend/app/main.py`：应用装配、中间件顺序、路由挂载、健康检查。
- `backend/app/common/auth.py`：JWT、当前用户、归属校验。
- `backend/app/common/auth_session.py`：Redis 会话与多端登录。
- `backend/app/common/rbac.py`：权限快照、`require_permission`、缓存失效。
- `backend/app/api/admin.py`：角色、菜单、接口权限、用户授权。
- `frontend/admin/src/pages/`：后台页面与动态菜单。

**演示**
1. 画出浏览器 → nginx → 后端 → MySQL/Redis 的请求路径。
2. 普通账号访问后台接口，展示 403。
3. 管理员给角色授权后重新请求，展示权限生效。

**追问**
- 登录五道检查？验证码、密码哈希、账号状态、Token 签名、Redis 会话。
- 权限缓存怎么失效？角色授权/菜单变更后按角色反查用户并失效快照。
- 越权怎么防？接口级 `require_permission` + 数据归属 `ensure_owner`。
- 为什么不用 Spring Security？自研 RBAC 覆盖认证、会话、接口权限、菜单与数据归属，现场可演示。
- 多端登录怎么处理？同账号多会话写 Redis，登出/禁用立即失效。

### A：接口契约、实时聊天与文件分片

**必须能指出**
- `backend/app/api/chat.py`：WebSocket 生命周期、心跳、seq、ACK、离线同步。
- `backend/app/api/conversations.py`：SSE 流式输出。
- `backend/app/api/files.py`：初始化、分片、完成、Range 下载。
- `frontend/traveler/src/components/FileUploadPanel.vue`：浏览器切片与续传。
- 统一错误码、分页、幂等中间件。
- 离线 OpenAPI 快照：`docs/api-reference/openapi.json`（67 个路径，含文件接口）。

**演示**
1. 打开 `/docs` 展示 REST 契约与统一错误结构。
2. 发一句话，展示 SSE 逐段返回。
3. 20MB 文件上传，中断后重新选择同一文件续传。
4. Range 请求下载，展示 206 与 `Content-Range`。

**追问**
- WebSocket 和 SSE 怎么选？双向聊天用 WS，单向流式用 SSE。
- seq 和 ACK 干什么？seq 保证顺序，ACK 支持离线补投与去重。
- 分片乱序怎么重组？按 `index * chunk_size` 偏移写入同一个 `.part` 文件。
- 断点信息存哪里？数据库 `uploaded_chunks` JSON + 服务端 `.part` 文件。
- 秒传依据？用户 + sha256 + 已完成记录。
- 分片损坏怎么办？完成时重算 sha256，不一致拒绝并提示重传。

### B：行程规划、智能体与资源缓存

**必须能指出**
- `backend/app/agent_core/`：意图、槽位、追问、LLM 适配。
- `backend/app/tools/`：五类工具并行、超时、降级、调用日志。
- `backend/app/itinerary/`：风格、地理聚类、预算、校验、版本、导出。
- `backend/app/api/resources.py`：城市、景点、酒店、字典缓存。

**演示**
1. 一句话生成行程，展示槽位追问。
2. 编辑一条，展示预算与版本变化。
3. 导出 PDF/长图，展示异步状态。
4. 连续请求城市字典，展示 Redis 缓存与命中率。

**追问**
- 一句话怎么变成行程？意图识别 → 槽位补齐 → 工具并行 → 行程引擎 → 校验 → 版本落库。
- LLM 不可用怎么办？自动降级为规则引擎，主流程仍可用。
- 工具超时怎么办？5 秒超时，标记降级，不阻塞整体。
- 预算怎么算？按天/交通/住宿/门票拆分，回写总预算。
- 资源缓存何时失效？TTL 兜底，数据更新后删 key；接受最终一致。
- 全文检索为什么没上 ES？当前数据量用 SQL 条件 + 索引足够，接口已收敛，后续可替换。

### C：用户行为、标签与前端双端

**必须能指出**
- `backend/app/profile/service.py`：事件采集、标签规则、画像查询。
- `backend/app/common/event_stream.py`：行为事件双写。
- `frontend/traveler/src/App.vue`：登录、SSE、导出轮询、完整流程。
- `frontend/traveler/src/utils/debounce.ts`：防重复提交。
- `frontend/admin/src/pages/DashboardPage.vue`：统计卡片与 ECharts 趋势。

**演示**
1. 连点登录，network 只有一条请求。
2. 生成行程、编辑、导出、分享，完整走通。
3. 登录后台看行程/导出/活跃用户/工具降级率与 7 天趋势。
4. 打开个人画像，展示标签来源与置信度。

**追问**
- 标签怎么来的？五类规则从行为事件派生，带来源与置信度。
- 标签实时吗？事件实时写入，标签由异步消费者/定时刷新，允许最终一致。
- 防抖和幂等的区别？防抖挡误触，幂等挡重试与多端并发。
- 前端怎么防 XSS？Vue 默认转义，不直接 `v-html` 用户输入，接口侧校验。
- 为什么用 ECharts？`/admin/trend` 按天聚合，ECharts 渲染折线/柱状图。
- 用户行为怎么采集？`record_event` 写事件表，同时发 Kafka/Redis Stream。

### E：消息队列、Redis 与定时任务

**必须能指出**
- `backend/app/common/event_stream.py`：Kafka 优先、Redis Stream 兜底。
- `backend/app/common/event_consumer.py`：消费组、提交位移、异常跳过。
- `backend/app/common/redis_client.py`：10 类键前缀、TTL、缓存统计、降级。
- `backend/app/common/scheduler.py`：每日任务、提醒窗口、导出清理。
- `backend/app/common/logging.py`、`request_log.py`：trace_id、滚动日志、审计。

**演示**
1. 触发导出，展示任务状态从 1 到 2。
2. `/health` 看 Redis 与缓存命中率。
3. 日志中按 trace_id 串起请求、工具调用与异步任务。
4. 展示出行提醒的窗口与 `reminder_sent_at` 幂等。

**追问**
- 消息丢失怎么防？生产确认、消费成功后提交位移、失败记录并重试；数据库是事实存储。
- 消息重复怎么防？消费幂等 + 业务唯一键 + Idempotency-Key。
- 消息顺序怎么保证？Kafka 按分区键分配，同一用户事件进同一分区。
- 堆积怎么办？消费组横向扩容，监控队列长度，失败进重试或死信。
- Redis 挂了怎么办？`REDIS_REQUIRED=false` 时降级为进程内实现。
- 定时任务多实例会重复吗？当前单实例；生产用分布式锁或独立 scheduler 进程。
- 日志怎么排查？trace_id + 请求日志 + 工具日志 + 审计表。

## 六、评分表里需要提前准备的“弱项回答”

1. **后端不是 Spring Boot/MyBatis**
   - 回答：项目选择 FastAPI + SQLAlchemy，重点在异步流式、工具编排和快速交付；同样具备分层、ORM、依赖注入、参数校验、自动 OpenAPI。若课程严格要求星号框架，我们承认这是架构取舍，但功能与技术能力完整。
2. **没有 Shiro/Spring Security**
   - 回答：自研 RBAC 覆盖 JWT 认证、Redis 会话、角色/菜单/接口权限、数据归属校验与权限快照失效，现场可演示 403 与授权生效。
3. **没有 ES**
   - 回答：当前数据量和检索需求用 SQL 条件 + 索引即可；检索接口已收敛，后续替换 ES 不影响前端。
4. **线程池不是完整 MQ**
   - 回答：这是课程环境下的轻量实现；同时项目已有 Kafka/Redis Stream 事件流，生产可把导出任务迁到同一套 MQ。

## 七、答辩前必做

- [ ] 执行数据库迁移：`20261211_share_reminder.sql`、`20261212_trip_archive_flag.sql`、`20261215_file_upload.sql`。
- [ ] `docker compose up -d --build`，确认 mysql/backend/frontend running。
- [ ] 准备 20MB 文件，验证分片上传、断点续传、Range 下载。
- [ ] 验证登录、生成、编辑、导出、分享、锦囊、景点酒店、后台统计与趋势。
- [ ] 准备截图：SSE、缓存头、导出状态、上传进度、分享只读页、后台趋势。
- [ ] 每人至少完整讲一遍自己的两个主题，控制在 4–5 分钟。
- [ ] 指定记录人，按答辩记录表记录老师问题与回答。

## 八、高频追问速答

1. 为什么选 FastAPI？异步、SSE、自动 OpenAPI，适合流式对话与工具编排。
2. 行程怎么保证可解释？规则引擎 + 预算拆分 + 降级标注。
3. LLM 不可用怎么办？自动降级为规则引擎。
4. 幂等怎么实现？Idempotency-Key + 结果记录，重复请求返回同一响应。
5. 限流怎么实现？Redis 窗口计数，超限统一错误码。
6. 文件秒传依据？用户 + sha256 + 已完成记录。
7. 分片乱序怎么重组？偏移写入同一文件，索引记录进度。
8. 消息重复怎么处理？消费幂等 + 业务唯一键。
9. 缓存一致性？TTL 兜底，写后删 key，接受最终一致。
10. 权限模型？用户-角色-菜单/接口权限，快照缓存。
11. 归档为什么独立字段？归档是展示属性，status 是生命周期，恢复不丢状态。
12. 提醒会不会重复？`reminder_sent_at` 幂等，窗口内失败每天重试。
13. 分享安全吗？高熵令牌、可撤销、只读字段裁剪；可扩展过期时间。
14. 测试覆盖什么？槽位、意图、端到端 API、权限、导出、标签、分享、提醒、文件。
15. 最大瓶颈？行程生成与导出；已用缓存、异步任务、并行工具缓解。
