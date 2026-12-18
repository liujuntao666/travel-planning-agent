"""数据库连接与会话管理：进程级 Engine + 每请求一个 Session。

Engine 在导入时创建，全进程共享连接池；Session 不跨请求复用，
请求结束必须关闭，否则连接池会被耗尽。
"""
# ══════════════════════════════════════════════════════════════════
# 数据库连接池、Session 与事务边界
# (9)  SQLAlchemy 的 Session 等价于 JPA 的持久化上下文；
# (10) MySQL 使用 SQLAlchemy 默认 QueuePool，显式开了 pool_pre_ping 防空闲断连；
# (12) autocommit=False，路由成功时显式 commit；未提交就异常时 close 会回滚。
# 注意：pool_size / max_overflow 目前使用默认值，生产可按并发量调优；
#       本项目是单体分层，不是微服务，但每个请求的 Session 生命周期是独立的。
# ══════════════════════════════════════════════════════════════════
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.common.config import settings


def _engine_kwargs(url: str) -> dict:
    """按方言裁剪连接参数：SQLite 需要放开线程校验，MySQL 走默认连接池。"""
    # pool_pre_ping 取连接前探活，避免 MySQL 空闲断开导致 “server has gone away”
    # pool_pre_ping 在取连接前做一次探活，避免 MySQL 空闲断开导致的「server has gone away」
    kwargs: dict = {"pool_pre_ping": True, "future": True, "echo": settings.db_echo}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return kwargs


engine = create_engine(settings.database_url, **_engine_kwargs(settings.database_url))
# autocommit=False，事务由业务代码显式 commit / rollback
# expire_on_commit=False：commit 后仍可读取 ORM 对象属性，避免序列化响应时触发额外查询
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：提供请求级 Session，异常时由调用方回滚，finally 保证归还连接。"""
    # 每个请求一个 Session；finally 关闭时，未提交事务会自动回滚
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """开发环境下自动建表；生产环境建议直接执行 deploy/mysql/init 下的脚本。"""
    # 开发/测试环境用 create_all 建表；生产用 deploy/mysql/init 的 SQL 初始化
    # 生产关闭 auto_create_tables 时直接跳过；SQLite 不受该开关约束，始终建表
    if not settings.auto_create_tables or settings.database_url.startswith("sqlite"):
        if settings.database_url.startswith("sqlite"):
            import app.models  # noqa: F401  确保模型注册
            from app.models.base import Base

            Base.metadata.create_all(bind=engine)
        return

    import app.models  # noqa: F401
    from app.models.base import Base

    Base.metadata.create_all(bind=engine)
