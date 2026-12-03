"""APScheduler 定时任务：每日刷新用户标签、清理过期导出文件。"""
import time

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from app.common.config import settings
from app.common.db import SessionLocal
from app.common.logging import get_logger
from app.models import TripExport, User
from app.profile.service import refresh_user_tags

log = get_logger(__name__)
_scheduler: AsyncIOScheduler | None = None


def _refresh_user_tags_daily() -> None:
    """逐个重算未删除用户的标签，单用户失败不影响其他用户。"""
    started = time.perf_counter()
    total = succeeded = failed = 0
    db = None
    try:
        # 每个 job 独立创建 Session，避免跨请求、跨任务共享导致事务和线程安全问题。
        db = SessionLocal()
        user_ids = list(
            db.scalars(select(User.id).where(User.deleted == 0).order_by(User.id))
        )
        total = len(user_ids)
        for user_id in user_ids:
            try:
                # 复用画像接口的规则重算函数，并按用户提交，避免一次失败回滚整批数据。
                refresh_user_tags(db, user_id)
                db.commit()
                succeeded += 1
            except Exception:
                failed += 1
                # 异常隔离在单用户粒度，只记日志，不让一个坏数据中断整批任务。
                log.exception("每日用户标签刷新失败，user_id=%s", user_id)
                try:
                    db.rollback()
                except Exception:
                    log.exception("用户标签刷新回滚失败，user_id=%s", user_id)
    except Exception:
        # 调度器只负责触发；job 异常统一吞掉并记录，避免影响后续调度。
        log.exception("每日用户标签刷新任务失败")
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                log.exception("每日用户标签刷新 Session 关闭失败")
        log.info(
            "每日用户标签刷新完成：处理=%d，成功=%d，失败=%d，耗时=%.3f 秒",
            total,
            succeeded,
            failed,
            time.perf_counter() - started,
        )


def _cleanup_expired_exports_daily() -> None:
    """删除 export_dir 中超过保留期的文件，并同步 TripExport.expired_flag 避免列表死链。

    文件命名约定为 {export_no}.{ext}（export_no 不含扩展名），从文件名 stem 即可反查
    TripExport 记录，单文件粒度隔离：删文件失败或 DB 更新失败都不影响其他文件。
    """
    started = time.perf_counter()
    removed = flagged = failed = 0
    db = None
    try:
        # 与标签任务相同，本 job 独占 Session，并在 finally 中归还连接。
        db = SessionLocal()
        retention_days = getattr(settings, "export_retention_days", 7)
        cutoff = time.time() - retention_days * 86400
        export_dir = settings.export_dir
        if export_dir.exists():
            for path in export_dir.iterdir():
                try:
                    if not path.is_file() or path.stat().st_mtime >= cutoff:
                        continue
                    path.unlink()
                    removed += 1
                    # 文件名 stem 就是 export_no；TripExport.export_no 唯一，查不到说明
                    # 记录已被软删或异常，静默跳过即可。
                    export_no = path.stem
                    record = db.scalar(
                        select(TripExport).where(
                            TripExport.export_no == export_no,
                            TripExport.deleted == 0,
                        )
                    )
                    if record is not None:
                        record.expired_flag = 1
                        db.commit()
                        flagged += 1
                except Exception:
                    failed += 1
                    log.exception("过期导出文件清理失败，path=%s", path)
        log.info(
            "过期导出文件清理完成：保留天数=%s，删除文件=%d，标记过期=%d，失败=%d，耗时=%.3f 秒",
            retention_days,
            removed,
            flagged,
            failed,
            time.perf_counter() - started,
        )
    except Exception:
        # 文件系统或数据库异常均只记录，不能向调度器抛出而中断后续任务。
        log.exception("过期导出文件清理任务失败")
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                log.exception("过期导出文件清理 Session 关闭失败")


def start_scheduler() -> None:
    """在 FastAPI lifespan 启动阶段注册并启动定时任务，导入模块时不会启动。"""
    global _scheduler
    if not getattr(settings, "scheduler_enabled", True):
        log.info("定时任务已由 scheduler_enabled 配置关闭")
        return
    if _scheduler is not None and _scheduler.running:
        return

    tag_cron = getattr(settings, "tag_refresh_cron", "0 3 * * *")
    export_cron = getattr(settings, "export_cleanup_cron", "30 3 * * *")
    # AsyncIOScheduler 与 FastAPI 共用事件循环；同步 job 由执行器运行，避免阻塞事件循环。
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        _refresh_user_tags_daily,
        CronTrigger.from_crontab(tag_cron),
        id="daily_tag_refresh",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _cleanup_expired_exports_daily,
        CronTrigger.from_crontab(export_cron),
        id="daily_export_cleanup",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    _scheduler = scheduler
    log.info("定时任务已启动：标签刷新=%s，导出清理=%s", tag_cron, export_cron)


def shutdown_scheduler() -> None:
    """在 FastAPI lifespan 关闭阶段停止调度器，不等待仍在执行的 job。"""
    global _scheduler
    if _scheduler is None:
        return
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
    log.info("定时任务已停止")
