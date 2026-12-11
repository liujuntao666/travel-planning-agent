"""密码重置验证码投递：优先 SMTP 邮件，未配置时降级为开发日志。

验证码永远不通过接口返回；只有 password_reset_debug（仅联调/测试）开启时
才在响应里附带明文，生产环境必须保持关闭。
"""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from app.common.config import settings
from app.common.logging import get_logger

log = get_logger(__name__)


def _smtp_ready() -> bool:
    """发信人、服务器都配好才算可用，避免半配置状态下连接失败重试。"""
    return bool(settings.smtp_host and settings.smtp_from)


def smtp_ready() -> bool:
    """供定时任务判断是否具备邮件投递能力。"""
    return _smtp_ready()


def _deliver(message: EmailMessage) -> bool:
    """按 SSL / STARTTLS 配置投递邮件，成功返回 True，异常只记日志。"""
    try:
        if settings.smtp_ssl:
            with smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_s
            ) as server:
                if settings.smtp_user:
                    server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(message)
        else:
            with smtplib.SMTP(
                settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_s
            ) as server:
                server.starttls(context=ssl.create_default_context())
                if settings.smtp_user:
                    server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(message)
        return True
    except Exception:  # noqa: BLE001
        log.exception("邮件发送失败，to=%s", message["To"])
        return False


def send_reset_code(email: str | None, code: str, ttl_minutes: int) -> str:
    """投递 6 位验证码，返回实际渠道 smtp / log。

    邮箱缺失或 SMTP 未配置时不静默丢弃：开发环境把验证码写入日志便于联调，
    生产环境只记录投递失败，避免验证码随日志泄露。
    """
    if not email or not _smtp_ready():
        _log_fallback(email, code, ttl_minutes)
        return "log"

    message = EmailMessage()
    message["Subject"] = f"{settings.app_name} · 密码重置验证码"
    message["From"] = formataddr((settings.app_name, settings.smtp_from))
    message["To"] = email
    message.set_content(
        f"你正在重置账号密码，验证码：{code}\n"
        f"有效期 {ttl_minutes} 分钟，请勿转发给他人。\n\n"
        "如果这不是你本人的操作，请忽略本邮件，密码不会被修改。"
    )
    try:
        if _deliver(message):
            return "smtp"
        _log_fallback(email, code, ttl_minutes)
        return "log"
    except Exception:  # noqa: BLE001
        # 邮件失败不向外抛：响应保持统一文案，避免通过报错差异探测账号
        log.exception("密码重置验证码邮件发送失败，email=%s", email)
        _log_fallback(email, code, ttl_minutes)
        return "log"


def send_trip_reminder(
    email: str | None,
    trip_title: str,
    start_date: str,
    day_count: int,
    dest_cities: str | None,
) -> bool:
    """发送出发前提醒邮件，返回是否真正投递成功；未配置 SMTP 或无邮箱返回 False。"""
    if not email or not _smtp_ready():
        log.warning("出行提醒未发送：缺少邮箱或 SMTP 未配置，email=%s", email or "未绑定")
        return False
    message = EmailMessage()
    message["Subject"] = f"{settings.app_name} · 行程出发提醒"
    message["From"] = formataddr((settings.app_name, settings.smtp_from))
    message["To"] = email
    message.set_content(
        f"你的行程「{trip_title}」将于 {start_date} 出发，共 {day_count} 天。\n"
        f"目的地：{dest_cities or '以行程单为准'}\n\n"
        "建议提前确认交通班次、酒店入住与景点预约信息，祝你旅途顺利。"
    )
    return _deliver(message)


def _log_fallback(email: str | None, code: str, ttl_minutes: int) -> None:
    """没有可用投递渠道时的兜底：开发环境落日志，生产环境只记告警。"""
    if settings.app_env == "dev" or settings.password_reset_debug:
        log.warning(
            "密码重置验证码（未走邮件）email=%s code=%s 有效期=%s分钟",
            email or "未绑定",
            code,
            ttl_minutes,
        )
    else:
        log.error(
            "密码重置验证码无法投递：未配置 SMTP 或账号未绑定邮箱，email=%s",
            email or "未绑定",
        )
