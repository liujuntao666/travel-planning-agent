# 旅游规划智能体系统（7 组）

基于大模型与智能体的全自动个性化旅行规划系统：一句话说出「去哪、几天、几人、预算」，系统自动查（实时信息）、自动算（时间与预算）、自动排（路线与节奏），输出完整可出行行程方案。

- C 端（本期已实现）：对话式行程规划、可视化编辑、智能重排、版本对比与切换、一键导出、公开分享、锦囊与景点酒店浏览、文件分片上传、AI 旅行顾问实时聊天
- B 端（管理控制台）：RBAC 角色/菜单/接口权限、行程/会话/导出记录只读查询、工具日志、经营统计与 ECharts 趋势、线路库与话术风格配置
- 边界：支付与预订交易不在本期范围内

## 技术栈

| 层 | 技术 |
|---|---|
| 前端 | Vue 3 + TypeScript + Vite，原生 Fetch + SSE 流式渲染 |
| 后端 | Python 3.11 + FastAPI + SQLAlchemy 2.0 |
| 数据库 | MySQL 8.0（33 张表，`deploy/mysql/init` 一键初始化） |
| 大模型 | OpenAI 兼容协议（Function Calling）；未配置 Key 时自动降级为规则引擎 |
| 部署 | Docker Compose（MySQL + 后端 + Nginx 前端） |

## 目录结构

```text
travel-planning-agent/
├─ frontend/
│  ├─ traveler/            # C 端：对话规划、行程面板、编辑、版本、导出
│  └─ admin/               # B 端：RBAC、运营统计、线路库与话术风格
├─ backend/
│  ├─ app/
│  │  ├─ agent_core/       # 意图识别、槽位抽取、LLM 适配、AI 服务（对话顾问 / 行程解读）与对话编排（FR-01）
│  │  ├─ itinerary/        # 七类风格、地理聚类排期、预算核算、校验、版本（FR-02/08/10）
│  │  ├─ tools/            # 五类工具并行网关、5s 超时、降级标注、调用日志（FR-03～06）
│  │  ├─ export/           # PDF / 长图 / 微信长文渲染（FR-07）
│  │  ├─ api/              # 会话、消息 SSE、行程编辑、资源与日志接口
│  │  ├─ models/           # 33 张表 ORM 模型
│  │  └─ common/           # 配置、数据库、错误码、日志
│  └─ tests/               # 槽位、意图、端到端 API 测试
├─ deploy/                 # docker-compose、.env.example、MySQL 初始化脚本
├─ eval/                   # 评测集与回归脚本（NFR-01/02/07）
└─ .github/                # CI（后端 ruff + pytest、前端 build）
```

接口文档、OpenAPI 描述与建表 SQL 等交付物不参与运行，已移至项目外一级目录 `../travel-planning-agent-artifacts`。

## 快速开始（Docker，推荐）

```bash
git clone <仓库地址> && cd travel-planning-agent/deploy
docker compose up -d --build
```

- C 端（推荐）：https://localhost:8443
- 管理端（推荐）：https://localhost:8444
- HTTP 回退：http://localhost:8080（C 端）、http://localhost:8081（管理端）
- 接口文档：http://localhost:8000/docs
- 健康检查：http://localhost:8000/health
- 演示账号：全新初始化时由 `deploy/mysql/init/02_init_data.sql` 预置，管理端 `admin / 123456`、游客端 `traveler / 123456`（答辩机现网已改为 `Admin@123456` / `Traveler@123456`，以实际库为准）
- MySQL 首次启动自动执行 `deploy/mysql/init/01_schema.sql`、`02_init_data.sql` 与 `03_local_resources.sql`
  （03 补充杭州/上海/成都/西安的景点、酒店、餐饮、城际交通与城市锦囊，`INSERT IGNORE` 可重复执行）
- HTTPS 证书由前端容器启动时自动签发（自签，SAN `localhost`/`127.0.0.1`），首次访问点一次「高级 → 继续前往」即可
- 端口冲突或需要填 `LLM_API_KEY` 时：`cp .env.example .env`，只改 `.env` 里的端口/密钥，再 `docker compose up -d`
- 停止：`docker compose down`（保留数据）；`docker compose down -v` 清库重来

离线答辩机可先导出/导入镜像：

```powershell
cd deploy
.\save-images.ps1          # 构建并导出 deploy-images.tar
.\load-images.ps1          # 干净环境导入并启动
```

## 本地开发

```bash
# 1. 基础设施（仅数据库）
cd deploy && docker compose up -d mysql

# 2. 后端
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8001

# 3. 前端
cd frontend/traveler
npm install
npm run dev
```

前端默认走同源相对路径 `/api/v1`：容器内由 Nginx 反代到后端，本地开发由 Vite 代理到 `http://127.0.0.1:8001`（[vite.config.ts](frontend/traveler/vite.config.ts)），需要指向其他后端时再用 `VITE_API_BASE` 覆盖。

## 核心接口

统一前缀 `/api/v1`，交互式文档见 `/docs`。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/users/login` | 按 open_id 登录/创建游客 |
| POST | `/conversations` | 新建会话 |
| GET | `/conversations?user_id=` | 会话列表 |
| GET | `/conversations/{id}` | 会话详情（消息、槽位、当前行程） |
| POST | `/conversations/{id}/messages` | 发送消息（非流式） |
| POST | `/conversations/{id}/messages/stream` | 发送消息（SSE：start/slots/tool/degrade/chunk/done/error） |
| GET | `/trips` | 我的行程列表（按更新时间倒序，支持标题/目的地检索） |
| GET | `/trips/{id}` | 行程详情（按天时间轴、预算、问题、降级说明） |
| PATCH/DELETE | `/trips/{id}` | 归档 / 恢复 / 删除行程 |
| POST | `/trips/{id}/resume` | 独立行程续聊（新建会话并绑定当前行程） |
| POST/DELETE | `/trips/{id}/share` | 生成 / 撤销公开分享链接 |
| GET | `/public/trips/{token}` | 免登录只读查看分享行程 |
| PATCH/DELETE | `/trips/{id}/items/{item_id}` | 修改时段 / 删除条目 |
| POST | `/trips/{id}/items/{item_id}/move` | 上移 / 下移 |
| POST | `/trips/{id}/items` | 新增条目 |
| POST | `/trips/{id}/lodgings/{lid}/replace` | 替换住宿 |
| POST | `/trips/{id}/replan` | 智能重排（规则：时段顺延 + 预算复核） |
| GET | `/trips/{id}/versions` | 版本列表 |
| GET | `/trips/{id}/versions/compare?base=&target=` | 版本对比 |
| POST | `/trips/{id}/versions/{vid}/activate` | 回退到指定版本 |
| POST | `/trips/{id}/exports` | 导出 PDF / LONG_IMAGE / WECHAT_ARTICLE |
| GET | `/trips/{id}/exports` | 导出记录 |
| GET | `/resources/cities\|pois\|hotels` | 城市、景点、酒店资源 |
| GET | `/meta/styles` | 七类行程风格 |
| GET | `/tips` | 旅行锦囊 |
| GET | `/admin/overview` | 后台经营统计（行程/会话/导出/活跃用户/工具降级率） |
| GET/POST/PATCH/DELETE | `/ops/routes` | 线路库（B 端运营配置） |
| GET/POST/PATCH/DELETE | `/ops/personas` | 智能体话术风格配置 |
| GET | `/tool-logs` | 工具调用日志（可按 trace / 会话 / 行程过滤） |
| POST | `/files` | 初始化分片上传（支持 sha256 秒传与断点续传） |
| PUT | `/files/{id}/chunks/{index}` | 上传单个分片（按偏移写入，可乱序） |
| GET | `/files/{id}` | 查询上传进度与缺失分片 |
| POST | `/files/{id}/complete` | 校验分片与 sha256 并完成上传 |
| GET | `/files/{id}/download` | 下载文件（支持 Range 断点续传） |
| GET | `/health` | 健康检查 |

## 演示脚本

1. 输入「从杭州出发去云南玩 5 天，2 个人，预算 8000 元，想慢节奏」→ 槽位逐项确认后生成完整行程
2. 右侧时间轴查看每日点位、用餐、住宿、交通与预算拆分
3. 手动改时段 / 删除条目 / 上下移 → 自动重算预算并生成新版本
4. 点击「智能重排」→ 按规则做时段顺延与预算复核，生成新版本（不调用大模型）
5. 继续对话「帮我加一天」「住得离景区近一点」→ 生成调整版本
6. 版本记录中任意两版对比，或回退到历史版本
7. 导出 PDF / 长图 / 微信长文，浏览器直接打开产物
8. 故障演练：`TOOL_OFFLINE=true` 重启后端后重新生成，行程与对话均标注「信息待确认」
9. 打开「出行锦囊」按城市筛选；打开「景点酒店」切换景点/酒店并搜索
10. 生成分享链接，用无痕窗口打开只读分享页；回到列表可归档、恢复、删除行程
11. 登录管理后台查看经营统计、工具日志、线路库与话术风格
12. 打开「文件上传」选择文件，分片上传后下载；中断后重新选择同一文件可续传

## 答辩与演示材料

- [接口快照](./docs/api-reference/openapi.json)：78 个 OpenAPI 路径、96 个接口，可导入 Apifox/Postman
- [十大技术答辩五人分工](./docs/technical-defense-division.html)：A–E 覆盖评分表全部十项技术答辩，可打印/导出 PDF
- [期末答辩方案](./docs/defense-plan.md)：评分维度映射、A–E 五人十大主题分工、逐人脚本与高频追问
- [技术分享安排](./docs/tech-sharing-plan.md)：nginx、异步导出、缓存预热的原有分工
- [彩排清单](./docs/rehearsal-checklist.md)：环境自检、演示数据与两轮彩排

## 测试与质量

```bash
cd backend
pip install -r requirements-dev.txt
ruff check app tests
pytest -q --cov=app --cov-report=term-missing

cd ../frontend/traveler
npm run build          # vue-tsc 类型检查 + 生产构建

cd ../admin
npm run build          # 管理后台类型检查 + 生产构建
```

CI 在 push / PR 到 `main`、`develop` 时自动执行后端 ruff + pytest，以及两端前端的构建。

## 分支模型

`main`（受保护，仅接收里程碑合并）← `develop`（日常集成）← `feature / fix`（日常开发）

- 功能分支命名：`feature/FR-02-itinerary`（带 FR 编号）
- 紧急修复：自 `main` 拉出 `hotfix/xxx`，合回 `main` 后同步 `develop`
- 提交规范：Conventional Commits，如 `feat(agent): 槽位缺失时逐项澄清追问 (FR-01) Closes #12`

## 里程碑

| 里程碑 | 范围 | 状态 |
|---|---|---|
| M1 核心闭环 | FR-01/02/03 | 已完成：一句话生成完整行程端到端可用 |
| M2 完整体验 | FR-04～08 | 已完成：交通/住宿/美食、编辑重排、导出 |
| M3 扩展与后台 | FR-09/10/11 | 已完成：锦囊与景点酒店浏览、公开分享、邮件出行提醒、B 端线路库 / 话术风格 / 经营统计 / 工具日志 |
| M4 回归与验收 | NFR | 已完成：30 项后端测试、ruff、双前端构建、CI 覆盖后端与两端前端 |

## AI 服务

两个场景共用 `agent_core/llm.py` 的 OpenAI 兼容客户端，未配置 `LLM_API_KEY` 或调用失败时自动降级，主链路不中断：

| 场景 | 能力 | 降级路径 |
|---|---|---|
| 自定义行程 | 意图/槽位抽取、调整指令解析（加天、换城、靠景区、禁忌、风格、交通）、行程自然语言解读 | 关键词规则 + 模板摘要 |
| 实时聊天 | 顾问话术生成，带最近 8 条上下文、用户标签与最近行程；`AI_CHAT_ENABLED=false` 可一键停止外部调用 | 关键词话术兜底 |

## 外部数据源

五类工具统一遵循「先查库、缺则回源、失败降级」：回源结果落库并标记 `data_source`，接口超时或未配置密钥时保持原有降级提示，不用估算值替代。

| 数据 | 来源 | 回源条件 | 未配置 / 失败 |
|---|---|---|---|
| 天气 | Open-Meteo（免密钥） | 行程日期在 `t_weather` 缺失 | 天气待确认 |
| 景点 / 酒店 / 餐饮 | 高德 Web 服务 | 目的地城市库中零结果 | 维持“信息待确认” |
| 航班 | Aviationstack（免费版 100 次/月） | 未指定或飞机优先，且该段库中零班次 | 班次信息待确认；免费版只有实时快照、不含票价 |
| 火车 / 高铁 | 预置班次（`PRESET_RAIL`） | 高铁/火车优先时只读库中预置数据 | 未覆盖线路保持“班次信息待确认”，不用航班硬凑 |

| 开关 | 默认 | 说明 |
|---|---|---|
| `WEATHER_API_ENABLED` | `true` | 置 `false` 后完全离线，只读库中已有天气 |
| `WEATHER_API_TIMEOUT_S` | `2.5` | 需小于 `TOOL_TIMEOUT_MS`，避免单工具 5 秒超时 |
| `AMAP_API_KEY` | 空 | 高德控制台创建「Web 服务」类型 Key；为空则景点/酒店/餐饮只读库 |
| `AVIATIONSTACK_API_KEY` | 空 | 免费注册后获取；为空则航班只读库 |

## 配置说明

所有配置通过环境变量覆盖（见 `deploy/.env.example`）：`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_MAX_TOKENS`、`AI_CHAT_ENABLED`、`AI_CHAT_TIMEOUT_S`、`WEATHER_API_ENABLED`、`AMAP_API_KEY`、`AVIATIONSTACK_API_KEY`、`DATABASE_URL`、`TOOL_TIMEOUT_MS`、`TOOL_OFFLINE`、`CORS_ORIGINS`、`SMTP_HOST` 等。

> 找回密码通过邮箱验证码完成，生产环境需配置 `SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD / SMTP_FROM`；
> 本地未配置 SMTP 时验证码只写后端日志，不会通过接口返回。
>
> 不要把真实密钥写入仓库；`.env` 已被 `.gitignore` 排除。

## 本地访问地址

| 服务 | 地址 |
|---|---|
| C 端旅行规划 | http://localhost:5173 |
| 管理后台 | http://localhost:5174 |
| 后端 API 文档 | http://127.0.0.1:8001/docs |

演示账号：`admin / 123456`、`traveler / 123456`（仅演示环境，部署到公网前务必修改）。
