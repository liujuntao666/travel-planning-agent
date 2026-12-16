"""Redis 客户端：会话、验证码、限流、权限与字典缓存共用。

默认优先连接 Redis；不可用时退化为进程内存储，保证本地无 Redis 也能启动，
但生产与验收环境必须配置 REDIS_URL（docker compose 已内置 redis 服务）。

内存降级只覆盖单进程：多 worker 或多实例之间不共享会话/限流计数，
因此 REDIS_REQUIRED=true 时应让连接失败直接启动失败，而不是静默降级。
"""
import fnmatch
import json
import threading
import time
from typing import Set

from app.common.config import settings
from app.common.logging import get_logger

log = get_logger(__name__)
_lock = threading.Lock()
_client = None
_backend = "uninitialized"
# 字典缓存命中统计：供 /health 展示，便于答辩时证明缓存确实生效
_cache_stats = {"hits": 0, "misses": 0, "sets": 0}


class MemoryRedis:
    """最小可用的 Redis 替代实现，仅覆盖本项目使用到的命令。

    不追求与 Redis 完全一致（无持久化、无淘汰策略、无多进程共享），
    只保证单机开发下会话/限流/缓存的基本语义可用。
    """

    def __init__(self) -> None:
        self._data: dict[str, str] = {}
        self._expires: dict[str, float] = {}
        self._sets: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    def _expired(self, key: str) -> bool:
        """惰性过期：读取时判断并顺手清理，等价于 Redis 的过期键被动删除。"""
        deadline = self._expires.get(key)
        if deadline is not None and deadline <= time.time():
            self._data.pop(key, None)
            self._expires.pop(key, None)
            self._sets.pop(key, None)
            return True
        return False

    def get(self, key: str) -> str | None:
        """读字符串值，已过期视为不存在。"""
        with self._lock:
            if self._expired(key):
                return None
            return self._data.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        """写字符串值；ex 为秒级 TTL，缺省表示不过期。"""
        with self._lock:
            self._data[key] = value
            if ex:
                self._expires[key] = time.time() + ex
            else:
                self._expires.pop(key, None)
            return True

    def delete(self, *keys: str) -> int:
        """批量删除，返回实际删除的键数（与 Redis 语义一致）。"""
        removed = 0
        with self._lock:
            for key in keys:
                removed += 1 if self._data.pop(key, None) is not None else 0
                self._expires.pop(key, None)
                self._sets.pop(key, None)
        return removed

    def exists(self, key: str) -> int:
        """判断键是否存在，字符串键与集合键都算存在。"""
        with self._lock:
            return 0 if self._expired(key) else int(key in self._data or key in self._sets)

    def incr(self, key: str, amount: int = 1) -> int:
        """自增计数，键不存在时从 0 开始，用于限流与失败计数。"""
        with self._lock:
            if self._expired(key):
                current = 0
            else:
                current = int(self._data.get(key, "0"))
            current += amount
            self._data[key] = str(current)
            return current

    def expire(self, key: str, seconds: int) -> bool:
        """给已存在的键设置过期时间，键不存在返回 False。"""
        with self._lock:
            if key in self._data or key in self._sets:
                self._expires[key] = time.time() + seconds
                return True
            return False

    def ttl(self, key: str) -> int:
        """返回剩余秒数：-1 表示永不过期，-2 表示键不存在。"""
        with self._lock:
            if self._expired(key):
                return -2
            deadline = self._expires.get(key)
            return int(deadline - time.time()) if deadline else -1

    def keys(self, pattern: str = "*") -> list[str]:
        """按 glob 模式列出键，仅供 cache_delete_pattern 使用。"""
        with self._lock:
            for key in list(self._data):
                self._expired(key)
            return [key for key in self._data if fnmatch.fnmatch(key, pattern)]

    def sadd(self, key: str, *values: str) -> int:
        """向集合添加成员，返回新增数量（已存在的不计）。"""
        with self._lock:
            bucket = self._sets.setdefault(key, set())
            before = len(bucket)
            bucket.update(values)
            return len(bucket) - before

    def srem(self, key: str, *values: str) -> int:
        """从集合移除成员，返回实际移除数量。"""
        with self._lock:
            bucket = self._sets.get(key)
            if not bucket:
                return 0
            before = len(bucket)
            bucket.difference_update(values)
            return before - len(bucket)

    def smembers(self, key: str) -> Set[str]:
        """返回集合全部成员的副本，避免调用方修改内部状态。"""
        with self._lock:
            return set(self._sets.get(key, set()))

    def ping(self) -> bool:
        """连通性探针，内存实现恒为 True。"""
        return True


def get_redis():
    """返回 Redis 客户端；首次调用时探测连接，失败则降级为内存实现。

    双重检查加锁：连接只建立一次，并发首调不会重复初始化。
    REDIS_REQUIRED=true 时连接失败直接抛错，避免生产环境静默降级。
    """
    global _client, _backend
    if _client is not None:
        return _client
    with _lock:
        if _client is not None:
            return _client
        try:
            import redis

            client = redis.Redis.from_url(
                settings.redis_url, decode_responses=True, socket_connect_timeout=2
            )
            client.ping()
            _client = client
            _backend = "redis"
            log.info("redis_connected: %s", settings.redis_url)
        except Exception as exc:  # noqa: BLE001
            if settings.redis_required:
                raise RuntimeError(f"Redis 不可用：{exc}") from exc
            _client = MemoryRedis()
            _backend = "memory"
            log.warning("redis_unavailable_fallback_memory: %s", exc)
        return _client


def redis_backend() -> str:
    """返回当前实际使用的后端（redis/memory），供健康检查展示。"""
    get_redis()
    return _backend


def cache_get(key: str) -> str | None:
    """读缓存字符串，未命中返回 None，并记录命中率。"""
    value = get_redis().get(key)
    with _lock:
        if value is None:
            _cache_stats["misses"] += 1
        else:
            _cache_stats["hits"] += 1
    return value


def cache_set(key: str, value: str, ttl_s: int | None = None) -> None:
    """写缓存字符串，ttl_s 为 None 表示不设过期。"""
    get_redis().set(key, value, ex=ttl_s)
    with _lock:
        _cache_stats["sets"] += 1


def cache_stats() -> dict:
    """返回字典缓存统计：条目数、命中/未命中/写入次数与命中率。"""
    entries = len(get_redis().keys("dict:*"))
    with _lock:
        hits = _cache_stats["hits"]
        misses = _cache_stats["misses"]
        sets = _cache_stats["sets"]
    total = hits + misses
    return {
        "entries": entries,
        "hits": hits,
        "misses": misses,
        "sets": sets,
        "hit_rate": round(hits / total, 4) if total else 0.0,
    }


def cache_delete(*keys: str) -> None:
    """批量删除缓存键，空参数直接跳过。"""
    if keys:
        get_redis().delete(*keys)


def cache_delete_pattern(pattern: str) -> None:
    """按模式删除缓存键；依赖 KEYS 扫描，仅用于低频的权限变更场景。"""
    client = get_redis()
    for key in client.keys(pattern):
        client.delete(key)


def cache_get_json(key: str) -> dict | list | None:
    """读 JSON 缓存，内容损坏时按未命中处理，避免脏数据阻断请求。"""
    raw = cache_get(key)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def cache_set_json(key: str, value: dict | list, ttl_s: int) -> None:
    """序列化为 JSON 写入缓存，ensure_ascii=False 保证中文可读。"""
    cache_set(key, json.dumps(value, ensure_ascii=False), ttl_s)
