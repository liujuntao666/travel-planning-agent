# deploy

演示与开发环境一条命令起停：MySQL 8.0 + FastAPI 后端 + Vue 前端（Nginx，含 HTTPS）。

```bash
cd deploy
docker compose up -d --build      # clone 后可直接执行，不需要任何仓库外文件或手工证书
```

| 服务 | 地址 | 说明 |
|---|---|---|
| C 端（推荐） | https://localhost:8443 | 对话规划、行程编辑、版本对比、导出、实时顾问聊天 |
| C 端 HTTP 回退 | http://localhost:8080 | 与改造前完全一致，仅用于抓包/排障 |
| 管理端（推荐） | https://localhost:8444 | RBAC、工具日志、数据大屏 |
| 管理端 HTTP 回退 | http://localhost:8081 | 同上，HTTP 回退 |
| 后端文档 | http://localhost:8000/docs | 容器内仍是 8000，宿主机端口由 `BACKEND_PORT` 决定 |
| 健康检查 | http://localhost:8000/health | 数据库与工具状态 |
| MySQL | localhost:3306 | 首次启动自动执行 `mysql/init` 下建表与种子数据 |

- 演示账号：全新初始化时由 `mysql/init/02_init_data.sql` 预置，管理端 `admin / 123456`、游客端 `traveler / 123456`（答辩机现网已改为 `Admin@123456` / `Traveler@123456`，以实际库为准；登录后可在个人中心修改）
- 端口冲突时只改 `deploy/.env`：`TRAVELER_HTTP_PORT` / `TRAVELER_HTTPS_PORT` / `ADMIN_HTTP_PORT` / `ADMIN_HTTPS_PORT` / `BACKEND_PORT` / `MYSQL_PORT` / `REDIS_PORT`，改完 `docker compose up -d` 即可
- `.env` 可选：不创建时全部使用 `docker-compose.yml` 里的默认值（默认端口 8080/8443/8081/8444/8000/3306/6379）；需要填 `LLM_API_KEY` 或改端口时再 `cp .env.example .env`
- `.env` 为本地真实配置，已被 .gitignore 排除，禁止提交
- 仅重建后端：`docker compose up -d --build backend`
- 查看日志：`docker compose logs -f backend`
- 停止并保留数据：`docker compose down`；清库重来：`docker compose down -v`
- 降级演练：在 `.env` 中设 `TOOL_OFFLINE=true` 后重启后端，行程会标注「信息待确认」
- ES（需要演示全文检索时）：`docker compose --profile search up -d`；本机 `http://127.0.0.1:9200` 供 Elasticvue 等桌面管理工具连接，不启动 search profile 时检索自动降级为数据库 LIKE
- 离线答辩机：`.\save-images.ps1` 导出 `deploy-images.tar`，在目标机执行 `.\load-images.ps1` 导入并启动

## 本地 HTTPS（自签证书）

两个前端 Nginx 同时监听 80 与 443：80 是回退入口，443 是答辩演示入口。证书不落仓库、不需要手工生成：

1. 前端镜像内置 `tls-entrypoint.sh`，容器启动时检测 `/etc/nginx/certs`（命名卷 `traveler-tls` / `admin-tls`）：有匹配的证书就直接复用，没有就用 `openssl` 现场签一张 SAN 为 `localhost` / `127.0.0.1`、有效期 825 天的自签证书。
2. 浏览器首次访问 `https://localhost:8443` 或 `https://localhost:8444` 会提示「您的连接不是私密连接」：
   - Chrome/Edge：点「高级」→「继续前往 localhost（不安全）」；
   - 每个端口各点一次，之后同一浏览器不再提示。
3. 换一台机器或删除命名卷（`docker volume rm deploy_traveler-tls deploy_admin-tls`）后重新 `docker compose up -d` 会自动重新签发。
4. 证书与私钥只存在于容器命名卷，`.gitignore` 已排除 `*.crt` / `*.key` / `certs/`。

前端所有请求走同源相对路径 `/api/...`，Nginx 反代到 `backend:8000`；聊天 WebSocket 在 HTTPS 下自动使用 `wss`（`window.location.protocol` 推导），不会产生混合内容。

## 生产部署（HTTPS，有域名时）

前置条件：服务器安装 Docker 与 compose 插件；安全组/防火墙只放行 22、80、443；两个域名（如 `app.example.com`、`admin.example.com`）的 A 记录已指向服务器。

```bash
git clone https://github.com/liujuntao666/travel-planning-agent.git
cd travel-planning-agent/deploy

cp .env.example .env
# 必改项：
#   AUTH_SECRET=$(openssl rand -hex 32)
#   MYSQL_ROOT_PASSWORD / MYSQL_PASSWORD 改为强密码
#   APP_DOMAIN=app.example.com  ADMIN_DOMAIN=admin.example.com
#   CORS_ORIGINS=https://app.example.com,https://admin.example.com
#   APP_ENV=prod
#   SEED_ADMIN_PASSWORD / SEED_DEMO_PASSWORD 改为强密码

docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps
```

- 对外仅暴露 80/443，MySQL、Redis、后端、两个前端都不再发布宿主机端口
- Caddy 自动申请并续期 Let's Encrypt 证书，访问 `https://app.example.com` 与 `https://admin.example.com`
- 没有域名时可把 Caddyfile 的域名改为 `:443` 并加 `tls internal` 使用自签名证书
- 反向代理后客户端 IP 由 `X-Forwarded-For` 传递，登录限流按真实 IP 生效
- 数据库备份：`docker exec travel-mysql mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction travel_planning > backup_$(date +%F).sql`
- 更新代码：`git pull && docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`

## 静态资源 CDN 接入

目标：`index.html` 留在源站，带哈希的 `assets/` 交给 CDN，接口与 SSE 继续直连源站。

1. 构建时指定 CDN 前缀（结尾必须带 `/`）：

```bash
cd frontend/traveler
VITE_CDN_BASE=https://cdn.example.com/traveler/ npm run build
```

2. 上传构建产物中的静态资源（只传 assets，不传 index.html）：

```bash
# 阿里云 OSS 示例
ossutil cp -r dist/assets oss://your-bucket/traveler/assets --update
# AWS S3 / Cloudflare R2 示例
aws s3 sync dist/assets s3://your-bucket/traveler/assets --cache-control "public,max-age=31536000,immutable"
```

3. 把 `dist/index.html` 交给源站（Nginx/Caddy），保持 `Cache-Control: no-cache`；它引用的 JS/CSS 已经是 CDN 绝对地址。

4. CDN 缓存规则：

| 路径 | 缓存 | 说明 |
|---|---|---|
| `/traveler/assets/*` | 1 年 + immutable | 文件名带内容哈希，可永久缓存 |
| `/traveler/index.html` | no-cache | 每次回源校验，保证发版立即生效 |
| `/api/*` | 不缓存 | 含鉴权与 SSE，必须回源；SSE 还需关闭缓冲 |
| `/static/*` | 不缓存或短缓存 | 导出文件按需回源，支持 Range |

5. 跨域：CDN 域名与站点域名不同，需在 CDN 侧开启 CORS（`Access-Control-Allow-Origin` 为站点域名），否则字体、sourcemap 等资源会被浏览器拦截。

6. 回源兜底：源站 Nginx 保留 `/assets/` 的 `try_files` 与长缓存配置，CDN 未命中时仍可正常返回，不需要改 `nginx.conf`。
