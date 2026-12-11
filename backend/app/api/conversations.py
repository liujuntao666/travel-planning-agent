"""会话接口：会话列表/详情/删除、发送消息，以及 SSE 流式生成行程。

路由级统一挂了 conversation:read，写操作再叠加 conversation:write；
所有会话都必须经 get_owned_conversation 校验归属（管理员放行）。
流式接口用 text/event-stream 增量下发，依赖 handle_message 的分段产出。
"""
import json
import time

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.agent_core.dialog import conversation_detail, handle_message
from app.common.auth import ensure_owner, get_current_user, get_owned_conversation
from app.common.db import get_db
from app.common.errors import NotFoundError
from app.common.pagination import PageParams, paginate
from app.common.rbac import require_permission
from app.models import Conversation, Message, RequirementSlot, Trip, User
from app.profile.service import record_event
from app.schemas.requests import ChatIn

# 读权限挂在 router 上，写权限只加到具体的写接口上，避免读接口误要写权限
READ_PERMISSION = [Depends(require_permission("conversation:read"))]
WRITE_PERMISSION = [Depends(require_permission("conversation:write"))]

router = APIRouter(
    prefix="/conversations", tags=["conversations"], dependencies=READ_PERMISSION
)


def _get_user(db: Session, conversation: Conversation) -> User:
    user = db.scalar(select(User).where(User.id == conversation.user_id, User.deleted == 0))
    if not user:
        raise NotFoundError("用户不存在")
    return user


@router.get("")
def list_conversations(
    user_id: int | None = Query(None, ge=1),
    keyword: str | None = Query(None, max_length=64),
    last_intent: str | None = Query(None, max_length=32),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """会话列表：user_id 缺省为本人，非管理员传他人 id 会被 ensure_owner 拒绝。"""
    target_user_id = user_id or current.id
    ensure_owner(current, target_user_id)
    stmt = select(Conversation).where(
        Conversation.user_id == target_user_id, Conversation.deleted == 0
    )
    if keyword:
        stmt = stmt.where(or_(
            Conversation.title.contains(keyword),
            Conversation.last_intent.contains(keyword),
        ))
    if last_intent:
        stmt = stmt.where(Conversation.last_intent == last_intent)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={
            "id": Conversation.id,
            "last_message_at": Conversation.last_message_at,
            "message_count": Conversation.message_count,
        },
        default_sort="id:desc",
    )
    page["items"] = [
        {
            "id": c.id,
            "title": c.title,
            "last_intent": c.last_intent,
            "current_trip_id": c.current_trip_id,
            "message_count": c.message_count,
            "last_message_at": c.last_message_at.isoformat() if c.last_message_at else None,
        }
        for c in page["items"]
    ]
    return page


@router.get("/{conversation_id}")
def detail(
    conversation_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """会话详情：包含消息、需求槽位与当前行程，先做归属校验再组装。"""
    return conversation_detail(db, get_owned_conversation(db, conversation_id, current))


@router.delete("/{conversation_id}", dependencies=WRITE_PERMISSION)
def delete_conversation(
    conversation_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """软删会话及其消息、槽位；行程不删，只解绑，仍可从「我的行程」进入。

    行程是用户花了多轮对话得到的成果，删除对话不应连带丢掉方案；
    消息与槽位走软删保留审计痕迹。
    """
    conversation = get_owned_conversation(db, conversation_id, current)
    conversation.deleted = 1
    for model in (Message, RequirementSlot):
        db.execute(
            update(model)
            .where(model.conversation_id == conversation_id, model.deleted == 0)
            .values(deleted=1)
        )
    # 解绑而非删除：会话删除后行程成为独立行程，列表接口仍能取到
    db.execute(
        update(Trip)
        .where(Trip.conversation_id == conversation_id, Trip.deleted == 0)
        .values(conversation_id=None)
    )
    record_event(db, current.id, "delete_conversation", "conversation", conversation_id)
    db.commit()
    return {"ok": True, "id": conversation_id}


@router.post("/{conversation_id}/messages", dependencies=WRITE_PERMISSION)
def send_message(
    conversation_id: int,
    payload: ChatIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """同步发送消息：一次请求内完成意图识别与回复生成；除路由级 conversation:read 外还需 conversation:write。"""
    conversation = get_owned_conversation(db, conversation_id, current)
    user = _get_user(db, conversation)
    result = handle_message(db, conversation, user, payload.content, payload.start_date)
    db.commit()
    return result.as_dict()


def _sse(event: str, data: dict) -> str:
    # SSE 帧格式：event 行 + data 行 + 空行结尾；ensure_ascii=False 保证中文原样下发
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/{conversation_id}/messages/stream", dependencies=WRITE_PERMISSION)
def send_message_stream(
    conversation_id: int,
    payload: ChatIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
):
    """SSE 流式生成：依次下发 start/slots/tool/degrade/chunk/done，异常时下发 error。

    事件含义：start 表示已开始；slots 是抽到的需求槽位；tool 是工具调用明细；
    degrade 表示工具降级；chunk 是回复文本片段，供前端渐进渲染；done 带行程与耗时；
    error 是流内异常，此时 HTTP 状态码已经是 200，只能靠事件体告知失败。
    """
    conversation = get_owned_conversation(db, conversation_id, current)
    user = _get_user(db, conversation)

    def event_stream():
        # 生成器持有请求级 db session：流未结束时 session 不释放，长连接期间不要做超长事务
        yield _sse("start", {"conversation_id": conversation.id})
        try:
            started = time.perf_counter()
            result = handle_message(
                db, conversation, user, payload.content, payload.start_date, stream=True
            )
            db.commit()
            yield _sse("slots", {"slots": result.slots, "missing_slots": result.missing_slots})
            for call in result.tool_calls:
                yield _sse("tool", call)
            if result.degraded:
                yield _sse("degrade", {"tools": result.degraded})
            # 分段输出文本，保证前端渐进渲染
            text = result.reply
            step = 18
            for i in range(0, len(text), step):
                yield _sse("chunk", {"content": text[i:i + step]})
            yield _sse("done", {
                "intent": result.intent,
                "conversation_id": result.conversation_id,
                "trip": result.trip,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "assistant_message_id": result.assistant_message_id,
            })
        except Exception as exc:  # 流式响应中无法再抛 HTTP 异常
            # 响应头已经发出，不能再改状态码，只能回滚事务并用 error 事件收尾
            db.rollback()
            yield _sse("error", {"message": str(exc)})

    # no-cache 防浏览器缓存；X-Accel-Buffering: no 让 Nginx 不要缓冲，否则 chunk 会被攒成一坨
    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
