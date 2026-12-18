"""日志初始化：只配置一次根 logger，同时输出到 stdout 与滚动文件。

用模块级标志位防重复挂载 handler，否则 reload/多次导入会出现重复日志行。
"""
# ══════════════════════════════════════════════════════════════════
# 日志框架
# (6) Python logging + RotatingFileHandler，等价于 logback 的滚动日志；
#     输出到控制台和 var/logs/app.log，每行带 trace_id，便于定位异常。
# ══════════════════════════════════════════════════════════════════
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.common.config import settings

_CONFIGURED = False


class _TraceIdFormatter(logging.Formatter):
    """在既有字段末尾补充 trace_id，非请求上下文统一显示为 '-'。"""
    # 日志格式统一追加 trace_id，定时任务等后台日志显示为 '-'
    def format(self, record: logging.LogRecord) -> str:
        # 延迟导入避免 request_log 获取 logger 时与日志初始化循环依赖
        from app.common.request_log import get_trace_id

        record.trace_id = get_trace_id() or "-"
        return super().format(record)


def setup_logging() -> None:
    """幂等初始化根 logger；重复调用直接返回，避免同一行日志被打印多次。"""
    # 只初始化一次，避免 reload 后重复挂 handler 导致日志重复
    global _CONFIGURED
    if _CONFIGURED:
        return

    formatter = _TraceIdFormatter(
        "%(asctime)s %(levelname)s %(name)s - %(message)s trace_id=%(trace_id)s"
    )
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    log_dir = Path(getattr(settings, "log_dir", Path("var/logs")))
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=int(getattr(settings, "log_max_bytes", 5 * 1024 * 1024)),
        backupCount=int(getattr(settings, "log_backup_count", 5)),
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(console_handler)
    root.addHandler(file_handler)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """取具名 logger，顺带确保日志已初始化，调用方无需关心配置时机。"""
    setup_logging()
    return logging.getLogger(name)
