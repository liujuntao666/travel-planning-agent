# 内容审核：对话链路的第一道闸门，位于 handle_message 落库用户消息之前。
# 输入为用户原始文本，输出 (是否放行, 风险标签)，同时把审核结论写入内容审核日志。
# 关键约束：这里只做同步词表匹配，不调用外部服务，保证主链路不被审核拖慢；
# 被拦截的消息仍会落库并留痕，便于事后追查，但不会触发意图识别与工具调用。
import hashlib
from datetime import datetime

from sqlalchemy.orm import Session

from app.models import ContentAuditLog

# 演示用最小词表；生产环境替换为第三方内容安全服务
# 同一文本命中多个类别时按字典顺序取第一个标签，即「先命中先归类」，避免重复报风险
RISK_WORDS = {
    "涉政": ("颠覆", "暴恐"),
    "广告": ("加微信", "私聊下单", "代购"),
    "低俗": ("约炮", "裸聊"),
}


def audit_text(db: Session, text: str, biz_type: str, biz_id: int | None = None,
               conversation_id: int | None = None) -> tuple[bool, str | None]:
    """返回 (是否放行, 风险标签)，并写入审核留痕（NFR-09）。

    只做 add 不做 commit：与调用方共享同一事务，避免审核记录先落库而业务消息回滚导致留痕失真。
    """
    label = None
    for risk, words in RISK_WORDS.items():
        if any(w in text for w in words):
            label = risk
            break
    passed = label is None
    log = ContentAuditLog(
        biz_type=biz_type,
        biz_id=biz_id,
        conversation_id=conversation_id,
        # 只存摘要不存原文，既满足留痕比对，又避免在日志表里留存敏感文本
        content_digest=hashlib.sha256(text.encode("utf-8")).hexdigest()[:32],
        audit_result="PASS" if passed else "REJECT",
        risk_level="LOW" if passed else "HIGH",
        risk_label=label,
        auditor="MACHINE",
        handle_action="放行" if passed else "拦截",
        audited_at=datetime.now(),
    )
    db.add(log)
    return passed, label
