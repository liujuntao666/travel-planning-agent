"""用户事件流发布：Kafka 优先、Redis Stream 兜底，均不可用时静默跳过。"""
import json
import threading

from app.common.config import settings
from app.common.logging import get_logger
from app.common.redis_client import get_redis

log = get_logger(__name__)
_producer = None
_producer_lock = threading.Lock()


def _get_kafka_producer():
    """懒加载 KafkaProducer，避免未配置 Kafka 时引入可选依赖或连接 broker。"""
    global _producer
    if _producer is not None:
        return _producer
    with _producer_lock:
        if _producer is None:
            from kafka import KafkaProducer

            servers = [
                item.strip()
                for item in getattr(settings, "kafka_bootstrap_servers", "").split(",")
                if item.strip()
            ]
            _producer = KafkaProducer(
                bootstrap_servers=servers,
                request_timeout_ms=1000,
                max_block_ms=500,
                api_version_auto_timeout_ms=500,
            )
    return _producer


def _log_kafka_send_error(exc: Exception) -> None:
    """异步发送失败只记录日志，不在业务请求中等待 broker 确认。"""
    log.warning("event_kafka_send_failed: %s", exc)


def publish_event(payload: dict) -> bool:
    """发布事件并返回是否已接收；任何异常均不外抛，也不影响同步落库。"""
    try:
        value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if getattr(settings, "kafka_bootstrap_servers", ""):
            try:
                future = _get_kafka_producer().send(
                    getattr(settings, "kafka_topic_events", "travel_user_events"),
                    key=str(payload.get("user_id", "")).encode("utf-8"),
                    value=value,
                )
                # 不调用 future.get()：异步回调处理失败，请求线程无需等待 broker。
                future.add_errback(_log_kafka_send_error)
                return True
            except Exception as exc:  # noqa: BLE001
                log.warning("event_kafka_publish_failed_fallback_redis: %s", exc)

        try:
            client = get_redis()
            # MemoryRedis 没有 Stream 命令；检测能力而不是把内存降级误当真实 Redis。
            if not callable(getattr(client, "xadd", None)):
                log.info("event_stream_skip: redis backend has no stream support")
                return False
            client.xadd(
                getattr(settings, "event_stream_key", "stream:user_events"),
                {"payload": value.decode("utf-8")},
                maxlen=10000,
                approximate=True,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("event_redis_publish_failed: %s", exc)
    except Exception as exc:  # noqa: BLE001
        log.warning("event_publish_failed: %s", exc)
    return False
