"""请求级访问日志：用 trace_id 串联同一请求内的业务日志与响应头。"""
# ══════════════════════════════════════════════════════════════════
# 日志与异常定位
# (6) 每个 HTTP 请求生成一个 trace_id，写入 ContextVar 与响应头 X-Trace-Id；
#     访问日志、业务日志都用同一个 trace_id，可以快速定位某次请求的完整链路。
# ══════════════════════════════════════════════════════════════════
import time
from contextvars import ContextVar
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.common.logging import get_logger

_trace_id_context: ContextVar[str] = ContextVar("trace_id", default="-")
_EXCLUDED_PATHS = {"/docs", "/openapi.json"}

log = get_logger("request")


def get_trace_id() -> str:
    """返回当前请求 trace_id；定时任务等非请求上下文返回 '-'。"""
    return _trace_id_context.get()


class RequestLogMiddleware:
    """纯 ASGI 访问日志中间件，逐块转发响应而不缓冲 SSE 数据。"""
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # WebSocket 没有 HTTP 状态码与响应头，直接透传且不读取消息体
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = uuid4().hex[:16]
        # trace_id 进入请求上下文，同时作为响应头返回给前端
        token = _trace_id_context.set(trace_id)
        path = scope.get("path", "")
        method = scope.get("method", "-")
        started_at = time.perf_counter()
        status_code = 500

        async def send_with_trace_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                message.setdefault("headers", [])
                MutableHeaders(scope=message)["X-Trace-Id"] = trace_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace_id)
        finally:
            if (
                path not in _EXCLUDED_PATHS
                and path != "/static"
                and not path.startswith("/static/")
            ):
                request = Request(scope)
                user_id = getattr(request.state, "user_id", "-")
                duration_ms = (time.perf_counter() - started_at) * 1000
                log.info(
                    "method=%s path=%s status_code=%s duration_ms=%.2f user_id=%s",
                    method,
                    path,
                    status_code,
                    duration_ms,
                    user_id,
                )
            _trace_id_context.reset(token)
