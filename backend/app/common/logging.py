"""日志初始化：只配置一次根 logger，输出到 stdout 交给容器采集。

用模块级标志位防重复挂载 handler，否则 reload/多次导入会出现重复日志行。
"""
import logging
import sys

_CONFIGURED = False


def setup_logging() -> None:
    """幂等初始化根 logger；重复调用直接返回，避免同一行日志被打印多次。"""
    global _CONFIGURED
    if _CONFIGURED:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s - %(message)s")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """取具名 logger，顺带确保日志已初始化，调用方无需关心配置时机。"""
    setup_logging()
    return logging.getLogger(name)
