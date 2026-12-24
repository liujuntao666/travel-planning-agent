"""集中配置：全部开关可由环境变量覆盖，缺省值面向本地开发。

环境变量文件按 (.env, ../deploy/.env) 顺序加载，后者覆盖前者；
settings 是模块级单例，进程内只解析一次，运行期不热更新。
"""
# ══════════════════════════════════════════════════════════════════
# 配置中心
# (2)(13) 数据库、Redis、ES、上传/导出目录全部由环境变量覆盖；
#         settings 是进程级单例；路径以 BASE_DIR 为基准，本地/容器只改环境变量或挂载。
# ══════════════════════════════════════════════════════════════════
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """应用配置，全部可通过环境变量覆盖（见 deploy/.env.example）。"""

    app_name: str = "旅游规划智能体系统"
    app_env: str = "dev"
    api_prefix: str = "/api/v1"
    cors_origins: str = "*"

    # 数据库：默认对齐《数据库设计说明书》的 MySQL 8.0
    database_url: str = (
        "mysql+pymysql://travel:travel_dev@127.0.0.1:3306/travel_planning?charset=utf8mb4"
    )
    db_echo: bool = False
    auto_create_tables: bool = True

    # 大模型（OpenAI 兼容协议）；未配置 key 时使用确定性规则引擎
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"
    llm_timeout_s: float = 20.0
    # AI 服务：行程解读与聊天顾问共用同一模型，但聊天对时延更敏感，单独给更短的超时
    llm_max_tokens: int = 700
    ai_chat_enabled: bool = True
    ai_chat_timeout_s: float = 12.0

    # 全文搜索：ES 可用时走 Elasticsearch，未配置/不可用时自动降级为数据库 LIKE
    # docker compose 会注入 ELASTICSEARCH_URL=http://elasticsearch:9200
    # ES 地址、索引名、超时、后端开关都在这里配置
    elasticsearch_url: str = ""
    elasticsearch_index: str = "travel_resources"
    elasticsearch_timeout_s: float = 3.0
    search_backend: str = "auto"  # auto / es / db
    search_reindex_interval_min: int = 10

    # 外部工具
    tool_timeout_ms: int = 5000
    tool_offline: bool = False  # 置 true 可做故障注入演练（NFR-05）

    # 天气 API（Open-Meteo，免密钥）：行程日期在库中缺失时回源补库，失败降级为「天气待确认」
    weather_api_enabled: bool = True
    weather_api_base: str = "https://api.open-meteo.com/v1/forecast"
    weather_geocode_base: str = "https://geocoding-api.open-meteo.com/v1/search"
    weather_api_timeout_s: float = 2.5  # 与 tool_timeout_ms 对齐，避免单工具 5 秒超时

    # 高德 Web 服务：景点/酒店/餐饮在某城市零结果时回源；未配置 key 时只读库
    amap_api_key: str = ""
    amap_base_url: str = "https://restapi.amap.com/v3"
    amap_timeout_s: float = 2.5

    # Aviationstack 航班（免费版 100 次/月）：交通段零结果时回源；未配置 key 时只读库
    aviationstack_api_key: str = ""
    aviationstack_base_url: str = "https://api.aviationstack.com/v1"
    aviationstack_timeout_s: float = 2.5

    # 行程
    default_start_offset_days: int = 7
    max_day_count: int = 15
    max_people: int = 20

    # 鉴权（HMAC-SHA256 签名令牌 + Redis 会话）
    # auth_token_ttl_s 是令牌与会话的存活期；authz_cache_ttl_s 只缓存权限快照，
    # 后者必须明显短于前者，才能让授权变更在可接受延迟内生效
    auth_secret: str = "travel-planning-dev-secret-change-me"
    auth_token_ttl_s: int = 7200
    authz_cache_ttl_s: int = 300
    allow_open_id_login: bool = True
    # 敏感字段加密密钥：为空时由 auth_secret 派生，仅够开发自测；
    # 生产必须单独配置（建议 32 位以上随机串），轮换后旧密文需要重新加密
    field_encryption_key: str = ""

    def masked(self) -> dict:
        """输出可安全打日志的配置摘要：只保留是否已配置与主机名，不出现任何密钥。"""
        def flag(value: str | None) -> str:
            return "已配置" if value else "未配置"

        def host(url: str | None) -> str:
            # 只取 host:port，丢掉账号密码与库名，避免日志泄漏连接串
            if not url or "://" not in url:
                return "-"
            tail = url.split("://", 1)[1]
            return tail.rsplit("/", 1)[0].split("@")[-1]

        return {
            "app_env": self.app_env,
            "database": host(self.database_url),
            "redis": host(self.redis_url),
            "llm": flag(self.llm_api_key),
            "smtp": flag(self.smtp_host),
            "encryption_key": "独立配置" if self.field_encryption_key else "由 auth_secret 派生",
            "kafka": flag(self.kafka_bootstrap_servers),
            "elasticsearch": flag(self.elasticsearch_url),
        }

    # Redis：会话、验证码、限流、权限与字典缓存
    # redis_required=False 时连接失败会降级为进程内 MemoryRedis，仅适合单机开发；
    # 生产必须置 true，否则多实例间会话/限流不共享
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_required: bool = False

    # 登录安全
    captcha_ttl_s: int = 120
    captcha_debug: bool = False  # 仅联调/自动化测试：验证码响应附带明文答案
    login_max_failures: int = 5  # 账号与 IP 两个维度各自独立计数，任一达到即锁定
    login_lock_s: int = 900
    login_rate_limit: int = 10
    login_rate_window_s: int = 60
    register_rate_limit: int = 5
    register_rate_window_s: int = 3600
    password_iterations: int = 200_000  # PBKDF2 迭代次数，已写入哈希串，改大不影响旧密码校验
    password_reset_ttl_s: int = 600
    password_reset_max_attempts: int = 5  # 单次验证码允许输错的次数，超过即作废
    # 对话与生成配额：按用户计数，防止单账号刷模型与第三方工具（登录/注册另有限流）
    chat_rate_limit: int = 30
    chat_rate_window_s: int = 60
    gen_rate_limit: int = 10
    gen_rate_window_s: int = 60
    export_rate_limit: int = 20
    export_rate_window_s: int = 600
    # 仅联调/自动化测试：找回密码响应附带验证码明文；生产必须保持 false
    password_reset_debug: bool = False

    # 找回密码邮件：未配置 SMTP 时验证码只写开发日志，不会返回给调用方
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_ssl: bool = True  # 465 端口用 SSL；587 端口改 false 走 STARTTLS
    smtp_timeout_s: float = 8.0

    # 初始化账号（首次启动自动创建，生产环境请立即修改密码）
    seed_rbac: bool = True
    seed_admin_username: str = "admin"
    seed_admin_password: str = "123456"
    seed_demo_username: str = "traveler"
    seed_demo_password: str = "123456"
    # 无有效角色时的兜底角色编码；仅作为旧单角色字段的默认值，权限判定仍走角色表
    default_role_code: str = "USER"

    # 日志：队列化写入，避免高并发下请求线程直接阻塞在磁盘 IO
    log_queue_enabled: bool = True
    log_queue_size: int = 10000

    # 幂等控制：Idempotency-Key 记录保留时长，过期后可复用同一标识
    idempotency_ttl_s: int = 86400

    # 列表分页：page_size 上限用于防止单次拉取过大导致慢查询与内存膨胀
    default_page_size: int = 20
    max_page_size: int = 100

    # 导出
    # 导出目录基于代码位置推导，容器内由 export-data 卷持久化
    export_dir: Path = BASE_DIR / "var" / "exports"
    # 导出文件对外 URL 前缀：为空时同源 /static 由 Caddy 直读共享卷；
    # 填 CDN 域名（如 https://cdn.example.com/traveler-static）后，
    # 生成 file_url 会直接指向 CDN，源站带宽压力更低，导出产物可跨节点访问
    static_mount: str = "/static"
    export_cdn_url: str = ""

    # 文件上传：分片落盘 + 元数据入库，默认单文件 50MB，分片 2MB
    # 上传路径可配置；compose 已挂载 upload-data 卷，容器重建不丢已上传文件
    upload_dir: Path = BASE_DIR / "var" / "uploads"
    upload_max_bytes: int = 50 * 1024 * 1024
    upload_default_chunk_size: int = 2 * 1024 * 1024
    upload_max_chunk_size: int = 5 * 1024 * 1024

    # 日志：控制台 + 滚动文件，trace_id 由请求中间件写入上下文
    log_dir: Path = BASE_DIR / "var" / "logs"
    log_file_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 5

    # 定时任务：进程内 APScheduler；多实例部署时只能在一个实例开启，否则任务会重复执行
    scheduler_enabled: bool = True
    tag_refresh_cron: str = "0 3 * * *"
    export_cleanup_cron: str = "30 3 * * *"
    export_retention_days: int = 7
    # 出行提醒：每天扫描 N 天后出发的行程并发送邮件，smtp 未配置时自动跳过
    trip_reminder_enabled: bool = True
    trip_reminder_days: int = 1
    trip_reminder_cron: str = "0 9 * * *"

    # 事件流：行为事件双写，DB 仍是事实存储，流只驱动异步标签等派生计算
    # kafka_bootstrap_servers 为空时退化到 Redis Stream；两者都不可用则跳过派生计算
    kafka_bootstrap_servers: str = ""
    kafka_topic_events: str = "travel_user_events"
    event_stream_key: str = "stream:user_events"
    event_consumer_group: str = "tag-workers"
    event_pipeline_enabled: bool = True

    model_config = SettingsConfigDict(
        env_file=(".env", "../deploy/.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )


@lru_cache
def get_settings() -> Settings:
    """进程内缓存配置实例，避免每次导入都重复读环境变量与 .env 文件。"""
    # 单例模式——配置只解析一次，避免反复读取环境变量和 .env
    return Settings()


settings = get_settings()
