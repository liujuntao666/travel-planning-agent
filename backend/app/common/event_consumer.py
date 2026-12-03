"""后台事件消费者：异步派生用户标签，不改变行为事件的同步事实落库。"""
import asyncio
import json
import os
import socket
import uuid

from app.common.config import settings
from app.common.db import SessionLocal
from app.common.logging import get_logger
from app.common.redis_client import get_redis
from app.profile.service import refresh_user_tags

log = get_logger(__name__)
_consumer_task: asyncio.Task | None = None


def _open_kafka_consumer():
    servers = getattr(settings, "kafka_bootstrap_servers", "")
    if not servers:
        return None
    try:
        from kafka import KafkaConsumer

        return KafkaConsumer(
            getattr(settings, "kafka_topic_events", "travel_user_events"),
            bootstrap_servers=[item.strip() for item in servers.split(",") if item.strip()],
            group_id="tag-workers",
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("event_consumer_kafka_unavailable: %s", exc)
        return None


def _open_redis_consumer():
    try:
        client = get_redis()
        commands = ("xgroup_create", "xreadgroup", "xack")
        if not all(callable(getattr(client, command, None)) for command in commands):
            return None
        stream_key = getattr(settings, "event_stream_key", "stream:user_events")
        group = getattr(settings, "event_consumer_group", "tag-workers")
        try:
            client.xgroup_create(stream_key, group, id="0-0", mkstream=True)
        except Exception as exc:  # noqa: BLE001
            # 组已存在是正常启动路径；其他错误才表示此后端不可用。
            if "BUSYGROUP" not in str(exc):
                raise
        consumer_name = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        return client, stream_key, group, consumer_name
    except Exception as exc:  # noqa: BLE001
        log.warning("event_consumer_redis_unavailable: %s", exc)
        return None


def _open_backend():
    consumer = _open_kafka_consumer()
    if consumer is not None:
        return "kafka", consumer
    redis_consumer = _open_redis_consumer()
    if redis_consumer is not None:
        return "redis", redis_consumer
    return None


def _refresh_tags(user_id: int) -> None:
    """每条事件使用独立 Session，避免后台任务之间共享事务或连接。"""
    db = SessionLocal()
    try:
        refresh_user_tags(db, user_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def _process_payload(payload: dict) -> None:
    user_id = int(payload["user_id"])
    await asyncio.to_thread(_refresh_tags, user_id)


def _decode_payload(raw) -> dict:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    payload = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(payload, dict):
        raise ValueError("事件 payload 必须是 JSON 对象")
    return payload


async def _consume_kafka(consumer) -> None:
    """Kafka 失败消息记录后继续，批次结束后提交位移，避免毒消息卡死。"""
    # 后续需要窗口聚合时，可用 Flink 作业消费同一 topic，无需改变事件结构。
    while True:
        try:
            batches = await asyncio.to_thread(consumer.poll, timeout_ms=1000, max_records=50)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("event_kafka_poll_failed: %s", exc)
            await asyncio.sleep(1)
            continue
        if not batches:
            continue
        for messages in batches.values():
            for message in messages:
                try:
                    await _process_payload(_decode_payload(message.value))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("event_kafka_handle_failed_skip: %s", exc)
        try:
            await asyncio.to_thread(consumer.commit)
        except Exception as exc:  # noqa: BLE001
            log.warning("event_kafka_commit_failed: %s", exc)


async def _consume_redis(client, stream_key: str, group: str, consumer_name: str) -> None:
    """Redis 仅 ACK 成功事件；失败事件留在 pending 列表，等待后续认领重试。"""
    while True:
        try:
            response = await asyncio.to_thread(
                client.xreadgroup,
                group,
                consumer_name,
                {stream_key: ">"},
                count=20,
                block=1000,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("event_redis_read_failed: %s", exc)
            await asyncio.sleep(1)
            continue
        for _, entries in response or []:
            for message_id, fields in entries:
                try:
                    raw = fields.get("payload", fields.get(b"payload"))
                    await _process_payload(_decode_payload(raw))
                    await asyncio.to_thread(client.xack, stream_key, group, message_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("event_redis_handle_failed_pending: id=%s error=%s", message_id, exc)


def _close_backend(kind: str, resource) -> None:
    if kind == "kafka":
        try:
            resource.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("event_kafka_close_failed: %s", exc)
    # Redis 客户端由 redis_client 全局复用，此处不能关闭，避免影响会话与缓存。


async def _consume_loop(backend) -> None:
    kind, resource = backend
    try:
        if kind == "kafka":
            await _consume_kafka(resource)
        else:
            await _consume_redis(*resource)
    finally:
        await asyncio.to_thread(_close_backend, kind, resource)


async def start_consumer() -> None:
    """启动唯一后台任务；没有可用流后端时只记录 info，不进入消费循环。"""
    global _consumer_task
    if _consumer_task is not None and not _consumer_task.done():
        return
    backend = await asyncio.to_thread(_open_backend)
    if backend is None:
        log.info("event_consumer_disabled: no Kafka or Redis Stream backend")
        return
    _consumer_task = asyncio.create_task(_consume_loop(backend), name="user-event-tag-consumer")
    log.info("event_consumer_started: %s", backend[0])


async def stop_consumer() -> None:
    """取消后台任务并等待其关闭消费者；重复调用安全。"""
    global _consumer_task
    task = _consumer_task
    _consumer_task = None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# 单进程内只有一个后台任务；多实例部署时，Kafka 固定组 tag-workers 按分区分配消息，
# Redis 使用同名消费组保证一条消息只交给一个消费者。失败重试或位移重复提交可能带来
# 重复事件，但 refresh_user_tags 是全删重建，重复执行仍幂等。
#
# t_user_event 始终是事件事实与审计存储：Stream 会近似截断、Kafka 也有保留期，不能替代 DB。
# 标签是可重算的派生数据，允许短暂延迟以换取请求链路低耦合；业务读取到的是最终一致结果。
