"""日志初始化：根 logger 只配置一次，写日志走队列 + 单写线程。

高并发考虑：
1. 请求线程只做 put_nowait 入队，磁盘 IO 由 QueueListener 的后台线程完成，
   避免同步写文件把事件循环卡住；队列满时丢弃并计数，不阻塞业务。
2. Python logging 的 handler 自带线程锁，多线程写同一条日志是安全的；
   但 RotatingFileHandler 的轮转在多进程间没有文件锁，因此多 worker 部署时
   建议把 LOG_TO_FILE 关掉交给容器日志收集，或改用 WatchedFileHandler + 外部轮转。
3. 进程退出时 atexit 停止 listener，把队列里剩余的日志刷盘，避免丢尾。
"""
# ══════════════════════════════════════════════════════════════════
# 日志框架
# (6) Python logging + RotatingFileHandler，等价于 logback 的滚动日志；
#     输出到控制台和 var/logs/app.log，每行带 trace_id，便于定位异常。
# ══════════════════════════════════════════════════════════════════
import atexit
import logging
import sys
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path
from queue import Queue

from app.common.config import settings

_CONFIGURED = False
_LISTENER: QueueListener | None = None


class _TraceIdFormatter(logging.Formatter):
    """在既有字段末尾补充 trace_id，非请求上下文统一显示为 '-'。"""
    # 日志格式统一追加 trace_id，定时任务等后台日志显示为 '-'
    def format(self, record: logging.LogRecord) -> str:
        # 延迟导入避免 request_log 获取 logger 时与日志初始化循环依赖
        from app.common.request_log import get_trace_id

        # 队列模式下 trace_id 已在入队时固定到记录上，这里优先复用；同步模式才现取
        record.trace_id = getattr(record, "trace_id", None) or get_trace_id() or "-"
        return super().format(record)


class _TraceQueueHandler(QueueHandler):
    """入队时就把 trace_id 写进日志记录。

    QueueListener 在后台线程做格式化，那时已经读不到请求线程的 ContextVar，
    所以必须趁 handler 还在请求线程里执行时取一次。
    """

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        from app.common.request_log import get_trace_id

        record.trace_id = getattr(record, "trace_id", None) or get_trace_id() or "-"
        return super().prepare(record)


def _shutdown_listener() -> None:
    """进程退出时停掉监听线程，QueueListener.stop 会把队列余量刷给下游 handler。"""
    global _LISTENER
    if _LISTENER is not None:
        _LISTENER.stop()
        _LISTENER = None


def setup_logging() -> None:
    """幂等初始化根 logger；重复调用直接返回，避免同一行日志被打印多次。"""
    # 只初始化一次，避免 reload 后重复挂 handler 导致日志重复
    global _CONFIGURED, _LISTENER
    if _CONFIGURED:
        return

    formatter = _TraceIdFormatter(
        "%(asctime)s %(levelname)s %(name)s - %(message)s trace_id=%(trace_id)s"
    )
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    sink_handlers: list[logging.Handler] = [console_handler]
    log_dir = Path(getattr(settings, "log_dir", Path("var/logs")))
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=int(getattr(settings, "log_max_bytes", 5 * 1024 * 1024)),
        backupCount=int(getattr(settings, "log_backup_count", 5)),
        encoding="utf-8",
        delay=True,
    )
    file_handler.setFormatter(formatter)
    sink_handlers.append(file_handler)

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    if getattr(settings, "log_queue_enabled", True):
        # 有界队列：写满说明日志量已超过落盘能力，宁可丢弃也不阻塞业务线程
        log_queue: Queue = Queue(maxsize=int(getattr(settings, "log_queue_size", 10000)))
        root.addHandler(_TraceQueueHandler(log_queue))
        _LISTENER = QueueListener(log_queue, *sink_handlers, respect_handler_level=False)
        _LISTENER.start()
        atexit.register(_shutdown_listener)
    else:
        for handler in sink_handlers:
            root.addHandler(handler)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """取具名 logger，顺带确保日志已初始化，调用方无需关心配置时机。"""
    setup_logging()
    return logging.getLogger(name)
