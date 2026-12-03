"""用户行为采集与规则打标：规则优先、可解释、可按用户整体清除。

刻意不引入模型打分：标签全部来自可枚举、可复算的规则（预算档位/行程时长/风格/活跃度/
导出偏好），好处是结果稳定、可向用户解释，答辩时也能逐条对应到代码。
隐含约束：
- 所有统计只读 deleted=0 的数据，软删记录不参与画像，避免删行程后标签仍残留。
- compute_rules 只产出候选标签，落库前还要用 TagDict 白名单过滤，防止写出字典里没有的编码。
- refresh_user_tags 采用「全删重建」而非增量更新：规则是全量计算的，增量合并易残留陈旧标签。
"""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.common.event_stream import publish_event
from app.models import TagDict, Trip, TripExport, UserEvent, UserTag

# 事件保留期：超期只保留聚合结果，原始行为明细删除
EVENT_RETENTION_DAYS = 180

# 预算档位中文到标签编码的映射；只有命中这里的档位才会计入预算标签
BUDGET_MAP = {"经济": "BUDGET_ECONOMY", "舒适": "BUDGET_COMFORT", "高端": "BUDGET_LUXURY"}


def record_event(
    db: Session,
    user_id: int,
    event_type: str,
    target_type: str | None = None,
    target_id: int | None = None,
) -> None:
    """登记一条用户行为事件；只入会话、不在此 commit，事务由调用方统一提交。"""
    db.add(
        UserEvent(
            user_id=user_id,
            event_type=event_type,
            target_type=target_type,
            target_id=target_id,
        )
    )
    # 双写：DB 负责事件事实与审计，流负责异步派生标签；发布失败不影响主流程。
    publish_event(
        {
            "user_id": user_id,
            "event_type": event_type,
            "target_type": target_type,
            "target_id": target_id,
            "created_at": datetime.now().timestamp(),
        }
    )


def _top(counter: Counter) -> tuple[str, float] | None:
    """取出现次数最多的键及其占比；空计数器返回 None，占比用于换算成 0-100 的分数。"""
    if not counter:
        return None
    total = sum(counter.values())
    code, count = counter.most_common(1)[0]
    return code, count / total


def _length_code(day_count: int) -> str:
    """把行程天数映射成时长标签：<=3 短途、>=7 长途、其余中程，边界值包含在内。"""
    if day_count <= 3:
        return "LENGTH_SHORT"
    if day_count >= 7:
        return "LENGTH_LONG"
    return "LENGTH_MEDIUM"


def compute_rules(db: Session, user_id: int) -> list[dict]:
    """按规则全量计算某用户的候选标签，返回 [{tag_code, score, confidence}]。

    各维度相互独立：某维度没有数据就跳过，不会因缺预算而影响风格标签。
    score 是 0-100 的展示分，confidence 是 0-1 的置信度（这里都用占比近似）。
    """
    trips = list(
        db.scalars(select(Trip).where(Trip.user_id == user_id, Trip.deleted == 0))
    )
    results: list[dict] = []

    # 预算档位：取用户行程里出现最多的档位，占比即置信度
    budget = _top(Counter(t.budget_level for t in trips if t.budget_level in BUDGET_MAP))
    if budget:
        results.append(
            {
                "tag_code": BUDGET_MAP[budget[0]],
                "score": round(budget[1] * 100, 2),
                "confidence": round(budget[1], 4),
            }
        )

    # 行程时长：先按天数归类再取众数
    length = _top(Counter(_length_code(t.day_count) for t in trips))
    if length:
        results.append(
            {
                "tag_code": length[0],
                "score": round(length[1] * 100, 2),
                "confidence": round(length[1], 4),
            }
        )

    # 风格偏好：style_code 为空的历史行程不参与统计
    style = _top(Counter(t.style_code for t in trips if t.style_code))
    if style:
        results.append(
            {
                "tag_code": f"STYLE_{style[0]}",
                "score": round(style[1] * 100, 2),
                "confidence": round(style[1], 4),
            }
        )

    # 活跃度：近 30 天事件数加权 + 行程数加权，封顶 100，再按阈值划分高中低
    if trips:
        since = datetime.now() - timedelta(days=30)
        event_count = (
            db.scalar(
                select(func.count(UserEvent.id)).where(
                    UserEvent.user_id == user_id,
                    UserEvent.deleted == 0,
                    UserEvent.created_at >= since,
                )
            )
            or 0
        )
        score = min(100, event_count * 8 + len(trips) * 15)
        code = "ACTIVITY_HIGH" if score >= 60 else ("ACTIVITY_MEDIUM" if score >= 25 else "ACTIVITY_LOW")
        results.append({"tag_code": code, "score": float(score), "confidence": 0.9})

    # 导出偏好：只统计成功（status==2）的导出记录，失败导出不计入画像
    exports = _top(
        Counter(
            db.scalars(
                select(TripExport.format)
                .join(Trip, Trip.id == TripExport.trip_id)
                .where(
                    Trip.user_id == user_id,
                    TripExport.deleted == 0,
                    TripExport.status == 2,
                )
            )
        )
    )
    if exports:
        results.append(
            {
                "tag_code": f"EXPORT_{exports[0]}",
                "score": round(exports[1] * 100, 2),
                "confidence": round(exports[1], 4),
            }
        )

    return results


def list_user_tags(db: Session, user_id: int) -> list[dict]:
    """查询用户已落库的标签，联字典表补齐名称/分类/描述；按字典排序号输出。"""
    rows = db.execute(
        select(UserTag, TagDict)
        .join(TagDict, TagDict.tag_code == UserTag.tag_code)
        .where(
            UserTag.user_id == user_id,
            UserTag.deleted == 0,
            TagDict.status == 1,
            TagDict.deleted == 0,
        )
        .order_by(TagDict.sort_no, UserTag.id)
    ).all()
    return [
        {
            "tag_code": tag.tag_code,
            "tag_name": dict_.tag_name,
            "category": dict_.category,
            "description": dict_.description,
            "score": float(tag.score),
            "confidence": float(tag.confidence),
            "source": tag.source,
            "updated_at": tag.updated_at.isoformat() if tag.updated_at else None,
        }
        for tag, dict_ in rows
    ]


def refresh_user_tags(db: Session, user_id: int) -> list[dict]:
    """重算并重建用户标签：算候选→按字典白名单过滤→全删重建→顺带清理过期事件。

    不在此 commit，事务由调用方控制；白名单过滤保证只写入启用中的标签字典项。
    """
    known = {
        item.tag_code: item
        for item in db.scalars(select(TagDict).where(TagDict.status == 1, TagDict.deleted == 0))
    }
    computed = [item for item in compute_rules(db, user_id) if item["tag_code"] in known]

    # 全删重建：规则是全量计算的，直接覆盖比逐条比对更简单可靠
    db.execute(delete(UserTag).where(UserTag.user_id == user_id))
    for item in computed:
        db.add(
            UserTag(
                user_id=user_id,
                tag_code=item["tag_code"],
                score=item["score"],
                confidence=item["confidence"],
                source="RULE",
            )
        )
    db.flush()

    # 顺带清理超过保留期的原始事件，只保留标签聚合结果，控制表体积
    cutoff = datetime.now() - timedelta(days=EVENT_RETENTION_DAYS)
    db.execute(
        delete(UserEvent).where(UserEvent.user_id == user_id, UserEvent.created_at < cutoff)
    )
    return list_user_tags(db, user_id)


def clear_user_tags(db: Session, user_id: int) -> int:
    """清空某用户的全部标签，返回删除行数；用于用户主动清除画像。"""
    result = db.execute(delete(UserTag).where(UserTag.user_id == user_id))
    return result.rowcount or 0
