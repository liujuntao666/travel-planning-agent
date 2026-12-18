"""幂等中间件：写请求按 Idempotency-Key 去重，成功响应可回放。

状态机：无记录 -> PROCESSING（先占位）-> DONE（仅 2xx 的 JSON 才落盘）
或删除占位（失败/非 JSON/抛异常），后者是为了让客户端能安全重试。
只处理写方法，且位于鉴权内层，因此能解析出 sub 作为记录归属人。
"""
# ══════════════════════════════════════════════════════════════════
# 幂等中间件（并发控制 / 过滤器）
# (8)(10) 写请求必须带 Idempotency-Key；同一个 key + 同一个请求体只执行一次。
# 状态机：无记录 → PROCESSING（先占位）→ DONE（仅 2xx JSON 落盘）；
# 失败/非 JSON/抛异常则删除占位，让客户端可以安全重试。
# 成功结果保存在 t_idempotency_record，重复请求可以回放响应。
# ══════════════════════════════════════════════════════════════════
import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from app.common.config import settings
from app.common.db import SessionLocal
from app.common.security import decode_token
from app.models import IdempotencyRecord

# 只有写方法才需要幂等；GET/HEAD 天然可重试，加去重反而会缓存过期数据
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# 认证类接口（验证码/密码登录、注册、找回）天然可重试，不要求请求标识
# 这些接口失败本就需要重复调用，强制 Idempotency-Key 会让前端登录流程更复杂
EXEMPT_PATHS = {
    f"{settings.api_prefix}/auth/login",
    f"{settings.api_prefix}/auth/register",
    f"{settings.api_prefix}/auth/logout",
    f"{settings.api_prefix}/auth/password/forgot",
    f"{settings.api_prefix}/auth/password/reset",
}


def _json_response(status: int, payload: dict, headers: dict | None = None) -> JSONResponse:
    """构造幂等相关的错误/回放响应，统一 JSON 结构。"""
    return JSONResponse(status_code=status, content=payload, headers=headers or {})


async def _read_body(receive) -> bytes:
    """把请求体完整读出（支持分块），以便计算摘要并原样回放给下游。"""
    chunks: list[bytes] = []
    while True:
        message = await receive()
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            break
    return b"".join(chunks)


def _replay_receive(body: bytes):
    """用已读出的 body 伪造 receive，保证下游仍能读到同样的请求体。"""
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


def _caller_id(headers: Headers) -> int | None:
    """从令牌里尽力解析调用者 id；解析失败返回 None，不影响主流程。"""
    authorization = headers.get("authorization") or ""
    if not authorization.startswith("Bearer "):
        return None
    try:
        return int(decode_token(authorization[7:].strip()).get("sub"))
    except Exception:
        return None


def _finish(key: str, status: int, body: bytes, content_type: str) -> None:
    """收尾：仅 2xx 且 JSON 才置 DONE 并可回放，其余一律删除占位以便重试。"""
    if not (200 <= status < 300) or "application/json" not in content_type:
        _drop(key)
        return
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        _drop(key)
        return
    with SessionLocal() as db:
        record = db.get(IdempotencyRecord, key)
        if not record:
            return
        record.state = "DONE"
        record.status_code = status
        record.response_body = text
        db.commit()


def _drop(key: str) -> None:
    """删除占位记录：失败请求不落 DONE，客户端可携带同一 key 重新执行。"""
    with SessionLocal() as db:
        record = db.get(IdempotencyRecord, key)
        if record:
            db.delete(record)
            db.commit()


class IdempotencyMiddleware:
    """唯一请求标识方案：写操作按 Idempotency-Key 去重，成功响应可回放。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        """写请求幂等控制：缺 key 报错、key 复用校验、PROCESSING 拦截、成功后回放。"""
        # 只处理写方法；SSE、登录等白名单直接透传，避免影响流式响应
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        # 流式接口（SSE）不能用一次性响应回放，白名单接口无需去重，直接透传
        if (
            method not in MUTATING_METHODS
            or not path.startswith(settings.api_prefix)
            or path.endswith("/messages/stream")
            or path in EXEMPT_PATHS
        ):
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        key = (headers.get("idempotency-key") or headers.get("x-request-id") or "").strip()
        if not key:
            response = _json_response(
                422,
                {"code": "IDEMPOTENCY_KEY_REQUIRED", "message": "写操作必须携带 Idempotency-Key 请求头"},
            )
            return await response(scope, receive, send)
        # 限长 64 与主键字段长度一致，避免超长 key 被数据库截断后误判为同一请求
        if len(key) > 64:
            response = _json_response(
                422,
                {"code": "IDEMPOTENCY_KEY_INVALID", "message": "Idempotency-Key 长度不得超过 64"},
            )
            return await response(scope, receive, send)

        body = await _read_body(receive)
        replay_receive = _replay_receive(body)
        # 摘要用于识别「同一个 key 被拿去发不同内容」的误用
        digest = hashlib.sha256(body).hexdigest()
        user_id = _caller_id(headers)

        with SessionLocal() as db:
            record = db.get(IdempotencyRecord, key)
            # 过期记录视为不存在，顺便清理，允许同 key 在 TTL 之后复用
            if record and record.expires_at and record.expires_at < datetime.now():
                db.delete(record)
                db.commit()
                record = None
            if record:
                if (
                    record.method != method
                    or record.path != path
                    or record.request_hash != digest
                ):
                    response = _json_response(
                        422,
                        {
                            "code": "IDEMPOTENCY_KEY_REUSED",
                            "message": "该请求标识已用于不同的请求内容",
                        },
                    )
                    return await response(scope, replay_receive, send)
                # 已完成则直接回放首次结果，附带标记便于前端识别
                if record.state == "DONE" and record.response_body:
                    response = _json_response(
                        record.status_code or 200,
                        json.loads(record.response_body),
                        {"Idempotent-Replayed": "true"},
                    )
                    return await response(scope, replay_receive, send)
                # 仍是 PROCESSING：说明首个请求还没结束，拒绝并发重放
                response = _json_response(
                    409,
                    {"code": "IDEMPOTENCY_IN_PROGRESS", "message": "相同请求标识正在处理中，请稍后重试"},
                )
                return await response(scope, replay_receive, send)

            db.add(
                IdempotencyRecord(
                    request_id=key,
                    user_id=user_id,
                    method=method,
                    path=path,
                    request_hash=digest,
                    state="PROCESSING",
                    expires_at=datetime.now() + timedelta(seconds=settings.idempotency_ttl_s),
                )
            )
            try:
                db.commit()
            except IntegrityError:
                # 主键冲突说明另一个并发请求刚插入同 key，这里按「处理中」拒绝
                db.rollback()
                response = _json_response(
                    409,
                    {"code": "IDEMPOTENCY_IN_PROGRESS", "message": "相同请求标识正在处理中，请稍后重试"},
                )
                return await response(scope, replay_receive, send)

        captured = {"status": 500, "content_type": ""}
        chunks: list[bytes] = []

        async def send_wrapper(message):
            """边转发响应边捕获状态码/类型/响应体，供收尾判断是否可回放。"""
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                for name, value in message.get("headers", []):
                    if name.lower() == b"content-type":
                        captured["content_type"] = value.decode("latin-1")
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, replay_receive, send_wrapper)
        except Exception:
            # 下游抛异常时不落 DONE，删掉占位让客户端能重试
            _drop(key)
            raise
        _finish(key, captured["status"], b"".join(chunks), captured["content_type"])
