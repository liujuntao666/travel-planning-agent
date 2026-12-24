"""应用装配入口：中间件、异常处理、路由与启动钩子。

启动顺序为「建表 -> RBAC 种子」，两步都幂等，重复启动不会产生脏数据；
中间件按 幂等 -> 鉴权 -> CORS 注册，Starlette 中后注册者位于外层，
所以真实请求流向是 CORS -> 鉴权 -> 幂等 -> 路由。
"""
# ══════════════════════════════════════════════════════════════════
# 项目搭建与数据持久化 —— 应用入口
# 本项目是 FastAPI，不是 Spring Boot；“启动类”是 app.main:app，
# 启动流程在下面的 lifespan 中：
#   日志 → 建目录 → 建表 → RBAC 种子 → 定时任务 → ES 索引 → 事件消费者
#   异常处理：422 参数错误中文化 + AppError/HTTPException 统一 JSON
#   过滤器：幂等 → 鉴权 → 访问日志 → CORS（后注册的在外层）
#   前后端连通：/docs、/health、/api/v1 路由，前端通过 VITE_API_BASE 或 Nginx 代理访问
# ══════════════════════════════════════════════════════════════════
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.agent_core.llm import llm_client
from app.api import (
    admin,
    auth,
    chat,
    conversations,
    dicts,
    exports,
    files,
    oplogs,
    ops,
    profile,
    public,
    resources,
    search,
    trips,
    users,
)
from app.common.auth_middleware import AuthMiddleware
from app.common.config import settings
from app.common.db import engine, init_db, pool_status
from app.common.errors import AppError, app_error_handler, http_error_handler
from app.common.event_consumer import start_consumer, stop_consumer
from app.common.idempotency import IdempotencyMiddleware
from app.common.logging import get_logger, setup_logging
from app.common.rbac import sync_permission_catalog
from app.common.redis_client import cache_stats, redis_backend
from app.common.request_log import RequestLogMiddleware
from app.common.scheduler import shutdown_scheduler, start_scheduler
from app.common.seed import seed_rbac
from app.search.service import refresh_search_index_with_retry


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动钩子：日志只配置一次，建表与种子都幂等，可安全重复执行。"""
    # 启动顺序不能乱；建表和 RBAC 种子都幂等，重复启动不会产生脏数据
    setup_logging()
    # 启动时打印一次脱敏配置摘要：哪些外部能力已接、密钥来源是什么，便于现场排障
    log.info("config_summary %s", settings.masked())
    settings.export_dir.mkdir(parents=True, exist_ok=True)  # 静态目录须在 mount 之前存在
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    init_db()
    seed_rbac()  # 只补齐缺失记录，不覆盖线上已调整的权限配置
    # 代码里的权限点自动对齐进 t_permission，避免新增接口要手工补录权限记录
    sync_permission_catalog(app)
    start_scheduler()  # 每日标签刷新与过期导出清理；多实例时只在一个实例开启
    search_task = None
    if settings.elasticsearch_url and settings.search_backend != "db":
        # ES 容器可能比后端晚就绪，放到后台线程重试，不阻塞应用启动。
        search_task = asyncio.create_task(asyncio.to_thread(refresh_search_index_with_retry))
    if settings.event_pipeline_enabled:
        await start_consumer()  # 无 Kafka/Redis Stream 时内部自动跳过，不影响主流程
    # 多实例部署时，WebSocket 消息靠 Redis 频道转发；Redis 不可用时该任务立即返回
    ws_task = asyncio.create_task(chat.ws_subscriber())
    try:
        yield
    finally:
        if not ws_task.done():
            ws_task.cancel()
        await stop_consumer()
        shutdown_scheduler()
        if search_task is not None and not search_task.done():
            search_task.cancel()


log = get_logger(__name__)

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="基于大模型与智能体的个性化旅行规划系统（C 端）：一句话生成行程、多轮调整、编辑重排、一键导出。",
    lifespan=lifespan,
)

# 过滤器链（中间件）注册顺序有讲究。
# 先注册的在内层：幂等只对已通过鉴权的写请求生效，避免匿名请求占用幂等记录
app.add_middleware(IdempotencyMiddleware)
# 注册顺序决定执行顺序：后注册的在外层，CORS 必须最外层以覆盖 401 响应
app.add_middleware(AuthMiddleware)
# 位于鉴权外层：401/403 也能记录到访问日志，并给响应打上 X-Trace-Id
app.add_middleware(RequestLogMiddleware)
# 最外层：401/403 等中间件直接返回的响应也要带上跨域头，否则前端拿不到错误详情
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",")] if settings.cors_origins != "*" else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # 浏览器需要读取该响应头，才能把页面上的请求与日志文件里的 trace_id 对上
    expose_headers=["X-Trace-Id"],
)


# 字段名到中文名的映射：把 pydantic 的英文校验报错翻译成可直接展示的提示
FIELD_LABELS = {
    "username": "用户名",
    "password": "密码",
    "new_password": "新密码",
    "nickname": "昵称",
    "email": "邮箱",
    "phone": "手机号",
    "account": "账号",
    "captcha_id": "验证码标识",
    "captcha_code": "图形验证码",
    "reset_token": "重置凭证",
    "role_code": "角色编码",
    "role_name": "角色名称",
    "menu_code": "菜单编码",
    "menu_name": "菜单名称",
    "perm_code": "权限编码",
    "perm_name": "权限名称",
    "resource": "资源分组",
    "method": "请求方法",
    "api_path": "接口路径",
    "parent_id": "上级菜单",
    "sort_no": "排序值",
}

# 针对格式类错误的更具体提示，优先级高于 FIELD_LABELS 的通用文案
FIELD_HINTS = {
    "username": "用户名需为 3-32 位字母、数字或下划线",
    "password": "密码需 8-64 位且同时包含字母与数字",
    "new_password": "新密码需 8-64 位且同时包含字母与数字",
    "email": "请输入正确的邮箱地址，例如 name@example.com",
    "phone": "手机号需为 6-20 位数字，可带 + 前缀",
    "role_code": "角色编码需 2-32 位，以大写字母开头，只能包含大写字母、数字和下划线，例如 OPERATOR、OPS_01",
    "menu_code": "菜单编码需 2-64 位，以小写字母开头，只能包含小写字母、数字和下划线，例如 admin_roles",
    "perm_code": "权限编码需 2-64 位，以小写字母开头，只能包含小写字母、数字、冒号、下划线和短横线，例如 rbac:role:create",
    "method": "请求方法需为 3-8 位大写字母，例如 GET、POST、PATCH",
}


def _describe_validation_error(item: dict) -> dict:
    """把单条 pydantic 错误翻译成 {field, label, message}，loc 去掉 body/query/path 前缀。"""
    loc = [str(part) for part in item.get("loc", []) if part not in ("body", "query", "path")]
    field = ".".join(loc)
    label = FIELD_LABELS.get(field, field or "参数")
    err_type = str(item.get("type", ""))
    ctx = item.get("ctx") or {}

    if err_type == "missing":
        message = f"缺少必填参数：{label}"
    elif err_type == "string_pattern_mismatch":
        message = FIELD_HINTS.get(field, f"{label}格式不正确")
    elif err_type == "string_too_short":
        message = f"{label}至少需要 {ctx.get('min_length')} 个字符"
    elif err_type == "string_too_long":
        message = f"{label}不能超过 {ctx.get('max_length')} 个字符"
    elif err_type == "value_error":
        message = str(item.get("msg", "")).replace("Value error, ", "")
    elif err_type in ("int_parsing", "bool_parsing", "float_parsing"):
        message = f"{label}需要填写数字"
    else:
        message = f"{label}不合法"

    return {"field": field or "body", "label": label, "message": message}


async def validation_error_handler(_: object, exc: RequestValidationError) -> JSONResponse:
    """统一 422 响应：保留逐字段 errors 供表单高亮，顶层 message 只放第一条。"""
    errors = [_describe_validation_error(item) for item in exc.errors()]
    # 顶层 message 直接给出第一条可操作的原因，避免前端只看到笼统的“参数校验失败”
    message = errors[0]["message"] if errors else "参数校验失败"
    return JSONResponse(
        status_code=422,
        content={"code": "VALIDATION_ERROR", "message": message, "errors": errors},
    )


# 业务异常、HTTP 异常、参数校验异常三类统一从这里出口（未捕获 500 由框架默认处理）
app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(HTTPException, http_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)

# 导出文件指向静态目录，由反向代理/静态文件服务直接读取
# 导出的行程文件走静态目录直链，省去额外的下载接口与鉴权绕行
settings.export_dir.mkdir(parents=True, exist_ok=True)
app.mount(settings.static_mount, StaticFiles(directory=settings.export_dir), name="static")

# 路由统一加 /api/v1 前缀；权限依赖在各路由模块里声明
app.include_router(auth.router, prefix=settings.api_prefix)
app.include_router(public.router, prefix=settings.api_prefix)
app.include_router(exports.router, prefix=settings.api_prefix)
app.include_router(admin.router, prefix=settings.api_prefix)
app.include_router(users.router, prefix=settings.api_prefix)
app.include_router(conversations.router, prefix=settings.api_prefix)
app.include_router(trips.router, prefix=settings.api_prefix)
app.include_router(files.router, prefix=settings.api_prefix)
app.include_router(resources.router, prefix=settings.api_prefix)
app.include_router(search.router, prefix=settings.api_prefix)
app.include_router(profile.router, prefix=settings.api_prefix)
app.include_router(chat.router, prefix=settings.api_prefix)
app.include_router(ops.router, prefix=settings.api_prefix)
app.include_router(dicts.router, prefix=settings.api_prefix)
app.include_router(oplogs.router, prefix=settings.api_prefix)


@app.get("/health")
def health() -> dict:
    """健康检查：DB 探活失败时返回 degraded 而非 5xx，便于探针区分「可用但降级」。"""
    # 健康检查不抛 500，DB 不通时返回 degraded，方便探针和排障
    db_ok = True
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "db_pool": pool_status(),
        "redis": redis_backend(),
        "cache": cache_stats(),
        "llm": "configured" if llm_client.enabled else "rule-engine",
        "ai": {
            "chat": "llm" if llm_client.enabled and settings.ai_chat_enabled else "keyword",
            "itinerary": "llm" if llm_client.enabled else "template",
        },
        "tool_timeout_ms": settings.tool_timeout_ms,
        "weather_api": "open-meteo" if settings.weather_api_enabled else "disabled",
        "external_data": {
            "amap": "configured" if settings.amap_api_key else "disabled",
            "aviationstack": (
                "configured" if settings.aviationstack_api_key else "disabled"
            ),
        },
        "env": settings.app_env,
    }


@app.get("/")
def root() -> dict:
    """根路径自描述，方便快速确认服务与文档入口。"""
    return {
        "name": settings.app_name,
        "docs": "/docs",
        "health": "/health",
        "api": settings.api_prefix,
    }
