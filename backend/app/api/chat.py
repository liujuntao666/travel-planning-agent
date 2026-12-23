"""旅行顾问实时聊天：WebSocket 长连接 + 消息落库 + seq 排序 + 离线补投。

对应《实时聊天系统技术与实现》中的关键机制：
握手鉴权、心跳保活、指数退避重连、ACK 与 clientId 去重、会话级 seq、
断线后按 lastSeq 增量同步、在线状态 TTL。
连接注册表与消息扇出都在进程内完成，因此只能单 worker 部署；
多实例需换 Redis Pub/Sub 或消息队列，这一点在下面的 CONNECTIONS 处再说明。
"""
# ══════════════════════════════════════════════════════════════════
# 【答辩讲解 · 实时聊天与 WebSocket】
#
# 普通 HTTP 是一次请求、一次响应，问完就结束。
# WebSocket 先发一个 HTTP 请求申请升级协议，服务端同意后，
# 浏览器和后端之间留下一条双向通道，双方都能主动推消息。
# 为什么不用 SSE？SSE 是服务端到浏览器的单向推送，
# 我们系统里 AI 生成行程确实用的 SSE；但人工聊天要双向，
# 而且要在线状态、已读，所以用 WebSocket。
# 代价是心跳、重连、序号这些都要自己做。
#
# 一条消息怎么做到不丢不重：
# 1. 连接先握手鉴权：JWT、Redis 会话、用户状态三道都检查通过，才 accept。
# 2. 客户端生成 client_id 作为幂等键，服务端先查它有没有落过库，
#    有就直接回原来的 ACK。
# 3. 没有的话，用 Redis 的 INCR 给这条消息发一个会话内递增的序号 seq，
#    写进数据库，先落库再回 ACK。客户端收到 ACK 才删掉本地待发队列。
# 4. 客户端 3 秒没收到 ACK，就带着同一个 client_id 重发；
#    数据库对 client_id 有唯一约束，重复提交会被拦下来，不会出现两条。
# 5. 断线重连：客户端带 last_seq 发 sync，只拉之后的消息；
#    顺序是先补历史，再重发未确认消息。
#
# 边界：连接注册表和广播都在一个进程内，所以目前单 worker 部署没问题，
# 多实例要换 Redis Pub/Sub，这也是我们下一步的改造点。
# ══════════════════════════════════════════════════════════════════
# ── 讲稿对应关系（答辩时按"讲稿第几页"找代码）─────────────────────
#   第 2 页 · WebSocket 是什么           → chat_socket（连接主循环）
#   第 3 页 第1点 · 握手鉴权              → _load_user
#   第 3 页 第2点 · client_id 幂等去重     → _handle_send
#   第 3 页 第3点 · Redis 发 seq / 先落库再 ACK → _next_seq、_handle_send
#   第 3 页 第5点 · 断线补消息（sync）      → _handle_sync
#   第 6 页 · 边界（单 worker / 进程内连接表） → CONNECTIONS、THREAD_SUBS
#   前端对应的部分在 frontend/traveler/src/api/chat.ts
# ────────────────────────────────────────────────────────────────
import asyncio
import json
from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent_core import ai_service
from app.common.auth import get_current_user
from app.common.auth_session import get_session
from app.common.config import settings
from app.common.db import SessionLocal, get_db
from app.common.errors import ForbiddenError, NotFoundError, UnauthorizedError
from app.common.logging import get_logger
from app.common.ratelimit import hit
from app.common.rbac import is_admin_user
from app.common.redis_client import get_async_redis, get_redis
from app.common.security import decode_token
from app.models import ChatMessage, ChatThread, User

router = APIRouter(prefix="/chat", tags=["chat"])
log = get_logger(__name__)

# 跨实例广播频道与实例标识：同一进程发出的消息，本机已推过，订阅回调里要跳过
WS_CHANNEL = "ws:broadcast"
_INSTANCE_ID = uuid4().hex

# 在线状态 TTL：客户端约每 30s 心跳续期，超过 90s 没续期即视为僵尸连接自动过期
ONLINE_TTL_S = 90
GATEWAY_ID = "local"
# 讲稿：第6页 边界（连接表在进程内，所以目前只能单 worker；多实例要 Redis Pub/Sub）
# user_id -> 该用户当前所有连接（多端并存）
# 注意：这是进程内字典，多 worker 之间不共享，扇出也只覆盖本进程内的连接
CONNECTIONS: dict[int, set[WebSocket]] = {}
# thread_id -> 订阅该会话的连接（用户端 + 顾问端）
THREAD_SUBS: dict[int, set[WebSocket]] = {}

MAX_CONTENT = 2000  # 单条消息上限，与 ChatIn 的 2000 保持一致


class ReadIn(BaseModel):
    # 已读游标：把 seq <= 该值的对端消息标记为已读
    seq: int = Field(ge=0)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _msg_dict(message: ChatMessage) -> dict:
    return {
        "id": message.id,
        "seq": message.seq,
        "sender_id": message.sender_id,
        "sender_role": message.sender_role,
        "content": message.content,
        "client_id": message.client_id,
        "read_flag": message.read_flag,
        "created_at": _iso(message.created_at),
    }


def _get_or_create_thread(db: Session, user: User) -> ChatThread:
    # 设计前提是「每个用户只有一个会话」；并发首次调用可能各建一条，靠查询复用降低概率，
    # 真正的唯一性需要数据库唯一约束兜底，这里不额外处理
    thread = db.scalar(
        select(ChatThread).where(ChatThread.user_id == user.id, ChatThread.deleted == 0)
    )
    if thread:
        return thread
    thread = ChatThread(user_id=user.id, title="旅行顾问咨询")
    db.add(thread)
    db.commit()
    db.refresh(thread)
    return thread


def _is_advisor(db: Session, user: User) -> bool:
    """顾问端身份由角色表的 is_super 决定，代码里不出现具体角色编码。"""
    return is_admin_user(db, user)


def _get_thread_for(db: Session, user: User, thread_id: int) -> ChatThread:
    # 顾问端可访问任意会话；普通用户只能访问自己的，越权直接 403
    thread = db.scalar(
        select(ChatThread).where(ChatThread.id == thread_id, ChatThread.deleted == 0)
    )
    if not thread:
        raise NotFoundError("聊天会话不存在")
    if not _is_advisor(db, user) and thread.user_id != user.id:
        raise ForbiddenError("无权访问他人的聊天会话")
    return thread


def _unread_count(db: Session, thread: ChatThread) -> int:
    # 未读数只统计「对方发来的、未读的」消息：用户视角是顾问消息，顾问视角则相反
    return (
        db.scalar(
            select(func.count(ChatMessage.id)).where(
                ChatMessage.thread_id == thread.id,
                ChatMessage.sender_role != "USER",
                ChatMessage.read_flag == 0,
                ChatMessage.deleted == 0,
            )
        )
        or 0
    )


@router.get("/thread")
def my_thread(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """获取（必要时创建）当前用户的唯一聊天会话，并返回未读数与最后 seq。"""
    thread = _get_or_create_thread(db, current)
    return {
        "thread_id": thread.id,
        "title": thread.title,
        "last_seq": thread.last_seq,
        "last_message_at": _iso(thread.last_message_at),
        "unread": _unread_count(db, thread),
        "online": True,
    }


@router.get("/threads/{thread_id}/messages")
def list_messages(
    thread_id: int,
    after_seq: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """按 seq 增量拉取历史消息：after_seq 之前的已读过，limit 上限 500 防止一次拉爆。"""
    thread = _get_thread_for(db, current, thread_id)
    rows = db.scalars(
        select(ChatMessage)
        .where(
            ChatMessage.thread_id == thread.id,
            ChatMessage.seq > after_seq,
            ChatMessage.deleted == 0,
        )
        .order_by(ChatMessage.seq.asc())
        .limit(limit)
    ).all()
    items = [_msg_dict(row) for row in rows]
    return {
        "items": items,
        "last_seq": items[-1]["seq"] if items else after_seq,
        # 取满 limit 就认为可能还有更多，属于保守判断，可能多一次空请求
        "has_more": len(items) == limit,
        "thread_last_seq": thread.last_seq,
    }


@router.post("/threads/{thread_id}/read")
def mark_read(
    thread_id: int,
    payload: ReadIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """HTTP 已读：把 seq <= 游标的对端消息置为已读，只动对方发的、未读的记录。"""
    thread = _get_thread_for(db, current, thread_id)
    advisor = _is_advisor(db, current)
    rows = db.scalars(
        select(ChatMessage).where(
            ChatMessage.thread_id == thread.id,
            ChatMessage.seq <= payload.seq,
            ChatMessage.sender_role != ("ADVISOR" if advisor else "USER"),
            ChatMessage.read_flag == 0,
        )
    ).all()
    for row in rows:
        row.read_flag = 1
    db.commit()
    return {"message": "ok", "updated": len(rows)}


# 讲稿：第3页 第3点（Redis INCR 发 seq）
def _next_seq(thread_id: int, db: Session) -> int:
    # 用 Redis INCR 做会话级发号，保证同一会话内 seq 单调递增；DB 不负责发号
    client = get_redis()
    key = f"chat:seq:{thread_id}"
    seq = int(client.incr(key))
    # 首次发号（Redis 刚被清空/重启）时用 DB 最大值回填，避免 seq 从 1 重新开始造成乱序
    if seq == 1:
        db_max = (
            db.scalar(select(func.max(ChatMessage.seq)).where(ChatMessage.thread_id == thread_id))
            or 0
        )
        if db_max:
            seq = db_max + 1
            client.set(key, seq)
    return seq


# 讲稿：第3页 第1点（握手鉴权：JWT + Redis 会话 + 用户状态）
def _load_user(token: str) -> User | None:
    # WebSocket 握手鉴权：JWT 有效性 + Redis 会话存在 + 用户未删除/未禁用，任一不满足即拒绝
    try:
        payload = decode_token(token)
    except UnauthorizedError:
        return None
    session = get_session(token)
    if not session or int(session.get("user_id", 0)) != int(payload.get("sub", 0)):
        return None
    with SessionLocal() as db:
        user = db.scalar(
            select(User).where(User.id == int(payload.get("sub", 0)), User.deleted == 0)
        )
        if not user or (user.status or 1) != 1:
            return None
        # 提前脱离 session，避免后续在别的 session 里访问过期对象
        db.expunge(user)
        return user


def _online_key(user_id: int) -> str:
    return f"chat:online:{user_id}"


def _register_online(user_id: int) -> None:
    # 每次心跳都续期 TTL；进程崩溃后 key 会自然过期，不会留下永久在线的僵尸状态
    get_redis().set(_online_key(user_id), f"{GATEWAY_ID}|web", ex=ONLINE_TTL_S)


def _unregister_online(user_id: int) -> None:
    # 多端场景：还有别的连接在线就不删 key；只删本网关写入的值，避免误删其他实例状态
    if CONNECTIONS.get(user_id):
        return
    client = get_redis()
    if client.get(_online_key(user_id)) == f"{GATEWAY_ID}|web":
        client.delete(_online_key(user_id))


async def _broadcast_local(thread_id: int, payload: dict, exclude: WebSocket | None = None) -> None:
    # 进程内扇出：遍历订阅该会话的连接逐个推送，发送失败的连接就地清理，属于尽力而为
    dead: list[WebSocket] = []
    for ws in list(THREAD_SUBS.get(thread_id, ())):
        if ws is exclude:
            continue
        try:
            await ws.send_json(payload)
        except Exception:  # noqa: BLE001
            dead.append(ws)
    for ws in dead:
        THREAD_SUBS.get(thread_id, set()).discard(ws)


async def _broadcast(thread_id: int, payload: dict, exclude: WebSocket | None = None) -> None:
    """跨实例广播：本机直接扇出，同时把消息投递给其他实例。

    单实例部署时 CONNECTIONS/THREAD_SUBS 就够用；多实例部署时各自只持有本进程
    的连接，必须靠 Redis 频道把消息转给别的实例。origin 用于让发布进程跳过
    自己发出去的消息，避免同一条消息推两遍。
    """
    await _broadcast_local(thread_id, payload, exclude)
    client = get_async_redis()
    if client is None:
        return
    message = json.dumps(
        {"origin": _INSTANCE_ID, "thread_id": thread_id, "payload": payload},
        ensure_ascii=False,
    )
    try:
        await client.publish(WS_CHANNEL, message)
    except Exception as exc:  # noqa: BLE001
        # 广播是尽力而为：Redis 不可用时本机已经推送成功，不影响主流程
        log.warning("WebSocket 跨实例广播失败：%s", exc)


async def ws_subscriber() -> None:
    """订阅广播频道，把其他实例发来的消息派发给本机订阅者；Redis 不可用时直接返回。"""
    client = get_async_redis()
    if client is None:
        log.info("Redis 不可用，WebSocket 广播退化为单实例模式")
        return
    pubsub = client.pubsub()
    await pubsub.subscribe(WS_CHANNEL)
    log.info("WebSocket 广播订阅已启动：%s", WS_CHANNEL)
    try:
        async for message in pubsub.listen():
            if message.get("type") != "message":
                continue
            try:
                data = json.loads(message["data"])
            except (TypeError, ValueError):
                continue
            if data.get("origin") == _INSTANCE_ID:
                continue  # 自己发的，本机已经在 _broadcast 里推送过
            await _broadcast_local(int(data["thread_id"]), data["payload"])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("WebSocket 广播订阅中断：%s", exc)
    finally:
        await pubsub.close()
        await client.close()


def _recent_history(db: Session, thread_id: int, exclude_text: str) -> list[dict]:
    """取最近 8 条消息作为聊天上下文；当前这条用户消息单独作为问题传入，避免重复。

    只回放内容非空的消息，失败占位或空文本不带进提示词，减少模型被无关内容带偏。
    """
    rows = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.thread_id == thread_id, ChatMessage.deleted == 0)
        .order_by(ChatMessage.seq.desc())
        .limit(8)
    ).all()
    history = [
        {"role": row.sender_role, "content": row.content or ""}
        for row in reversed(rows)
        if (row.content or "").strip()
    ]
    if history and history[-1]["role"] == "USER" and history[-1]["content"] == exclude_text:
        history.pop()
    return history


async def _auto_reply(thread_id: int, user_text: str) -> None:
    """AI 顾问自动回复：先读上下文，再把模型调用放进线程池，避免阻塞 WebSocket 事件循环。

    读库与写库分两个 session：模型调用耗时较长，期间不能一直占着连接；
    模型失败时 ai_service 内部已回退关键词话术，这里只额外兜住未预料的异常。
    """
    await asyncio.sleep(0.6)  # 留出「正在输入」的观感，也给前端 ACK 渲染时间
    with SessionLocal() as db:
        thread = db.get(ChatThread, thread_id)
        if not thread:
            return
        user = db.scalar(select(User).where(User.id == thread.user_id, User.deleted == 0))
        history = _recent_history(db, thread_id, user_text)
        context = ai_service.advisor_context(db, user) if user else "暂无用户资料"
    try:
        content, source = await asyncio.to_thread(
            ai_service.advisor_reply, user_text, history, context
        )
    except Exception as exc:  # 模型层异常不能影响消息投递
        log.warning("advisor AI failed, fallback to keyword: %s", exc)
        content, source = ai_service.keyword_reply(user_text), "RULE"
    log.info("advisor reply source=%s thread=%s", source, thread_id)
    with SessionLocal() as db:
        thread = db.get(ChatThread, thread_id)
        if not thread:
            return
        seq = _next_seq(thread_id, db)
        message = ChatMessage(
            thread_id=thread_id,
            seq=seq,
            sender_id=None,
            sender_role="ADVISOR",
            content=content,
        )
        db.add(message)
        thread.last_seq = seq
        thread.last_message_at = datetime.now()
        db.commit()
        db.refresh(message)
        payload = _msg_dict(message)
    await _broadcast(thread_id, {"type": "message", "message": payload})


# 讲稿：第3页 第2、3点（client_id 去重；先落库再 ACK）
async def _handle_send(ws: WebSocket, user: User, thread_id: int, payload: dict) -> None:
    content = (payload.get("content") or "").strip()
    client_id = (payload.get("client_id") or "").strip() or None
    if not content:
        await ws.send_json({"type": "error", "code": "EMPTY", "message": "消息不能为空"})
        return
    if len(content) > MAX_CONTENT:
        await ws.send_json({"type": "error", "code": "TOO_LONG", "message": "消息过长"})
        return
    # 对话配额按用户计数：超限只回错误事件，不断开连接，客户端可稍后重试
    if not hit(f"chat:{user.id}", settings.chat_rate_limit, settings.chat_rate_window_s):
        await ws.send_json(
            {"type": "error", "code": "RATE_LIMITED", "message": "发送过于频繁，请稍后再试"}
        )
        return

    with SessionLocal() as db:
        advisor = _is_advisor(db, user)
        # 幂等第一道：同一 client_id 已落库就直接回放 ack，不重复插入
        if client_id:
            existing = db.scalar(
                select(ChatMessage).where(ChatMessage.client_id == client_id)
            )
            if existing:
                await ws.send_json(
                    {
                        "type": "ack",
                        "client_id": client_id,
                        "id": existing.id,
                        "seq": existing.seq,
                        "duplicate": True,
                    }
                )
                return
        seq = _next_seq(thread_id, db)
        message = ChatMessage(
            thread_id=thread_id,
            seq=seq,
            sender_id=user.id,
            sender_role="ADVISOR" if advisor else "USER",
            content=content,
            client_id=client_id,
        )
        db.add(message)
        thread = db.get(ChatThread, thread_id)
        thread.last_seq = seq
        thread.last_message_at = datetime.now()
        try:
            db.commit()
        except IntegrityError:
            # 幂等第二道：并发下两个相同 client_id 同时提交，唯一约束会让后者失败，
            # 此时回滚并回放已存在的那条，保证客户端只看到一条消息
            db.rollback()
            existing = (
                db.scalar(select(ChatMessage).where(ChatMessage.client_id == client_id))
                if client_id
                else None
            )
            if existing:
                await ws.send_json(
                    {
                        "type": "ack",
                        "client_id": client_id,
                        "id": existing.id,
                        "seq": existing.seq,
                        "duplicate": True,
                    }
                )
            return
        db.refresh(message)
        data = _msg_dict(message)

    # 先落库再 ACK：客户端收到 ack 时消息一定已持久化，可安全清除本地待发队列
    await ws.send_json(
        {"type": "ack", "client_id": client_id, "id": data["id"], "seq": data["seq"]}
    )
    await _broadcast(thread_id, {"type": "message", "message": data}, exclude=ws)
    if not advisor:
        # 自动回复放后台任务，避免阻塞当前连接的收发；代价是进程重启会丢掉未完成的任务
        asyncio.create_task(_auto_reply(thread_id, content))


# 讲稿：第3页 第5点（断线重连后按 last_seq 补消息）
async def _handle_sync(ws: WebSocket, thread_id: int, after_seq: int) -> None:
    # 断线重连后按 last_seq 增量补拉，单次最多 500 条，更多的让客户端再发一次 sync
    with SessionLocal() as db:
        rows = db.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.thread_id == thread_id,
                ChatMessage.seq > after_seq,
                ChatMessage.deleted == 0,
            )
            .order_by(ChatMessage.seq.asc())
            .limit(500)
        ).all()
        messages = [_msg_dict(row) for row in rows]
    await ws.send_json(
        {
            "type": "sync",
            "messages": messages,
            "last_seq": messages[-1]["seq"] if messages else after_seq,
        }
    )


async def _handle_read(ws: WebSocket, user: User, thread_id: int, seq: int) -> None:
    # WS 版已读：与 HTTP 版语义一致，额外把已读事件广播给同会话的对方
    with SessionLocal() as db:
        advisor = _is_advisor(db, user)
        rows = db.scalars(
            select(ChatMessage).where(
                ChatMessage.thread_id == thread_id,
                ChatMessage.seq <= seq,
                ChatMessage.sender_role != ("ADVISOR" if advisor else "USER"),
                ChatMessage.read_flag == 0,
            )
        ).all()
        for row in rows:
            row.read_flag = 1
        db.commit()
    await _broadcast(thread_id, {"type": "read", "seq": seq}, exclude=ws)


# 讲稿：第2页（WebSocket 连接主循环）+ 第3页 第1点（握手鉴权在这里调用）
@router.websocket("/ws")
async def chat_socket(
    websocket: WebSocket,
    token: str | None = Query(None),
    thread_id: int | None = Query(None),
) -> None:
    """聊天长连接：握手先鉴权再 accept，按 role 决定订阅哪个会话，循环处理 ping/send/sync/read。"""
    # 鉴权必须在 accept 之前：令牌无效时直接以 4401 关闭，不建立可收发消息的连接
    user = _load_user(token or "")
    if not user:
        await websocket.close(code=4401)
        return

    with SessionLocal() as db:
        if _is_advisor(db, user):
            # 顾问端不自动建会话，必须显式指定要接入的用户会话，否则 4404
            if not thread_id:
                await websocket.close(code=4404)
                return
            thread = _get_thread_for(db, user, thread_id)
        else:
            thread = _get_or_create_thread(db, user)
        active_thread_id = thread.id
        last_seq = thread.last_seq

    await websocket.accept()
    CONNECTIONS.setdefault(user.id, set()).add(websocket)
    THREAD_SUBS.setdefault(active_thread_id, set()).add(websocket)
    _register_online(user.id)

    # ready 帧告诉客户端会话 id、当前最大 seq 与心跳间隔，客户端据此决定是否先 sync
    await websocket.send_json(
        {
            "type": "ready",
            "user_id": user.id,
            "role": user.role,
            "thread_id": active_thread_id,
            "last_seq": last_seq,
            "heartbeat_s": 30,
        }
    )

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue  # 非法 JSON 直接丢弃，不打断连接
            kind = payload.get("type")
            if kind == "ping":
                _register_online(user.id)  # 心跳即续期在线 TTL
                await websocket.send_json({"type": "pong"})
            elif kind == "send":
                await _handle_send(websocket, user, active_thread_id, payload)
            elif kind == "sync":
                await _handle_sync(websocket, active_thread_id, int(payload.get("last_seq") or 0))
            elif kind == "read":
                await _handle_read(websocket, user, active_thread_id, int(payload.get("seq") or 0))
    except WebSocketDisconnect:
        pass
    finally:
        # 连接断开时把自己从两张表里摘掉，只有最后一个连接消失才清在线状态
        CONNECTIONS.get(user.id, set()).discard(websocket)
        THREAD_SUBS.get(active_thread_id, set()).discard(websocket)
        if not CONNECTIONS.get(user.id):
            CONNECTIONS.pop(user.id, None)
        _unregister_online(user.id)
