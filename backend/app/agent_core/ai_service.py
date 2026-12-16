# AI 服务层：把大模型能力落到两个业务场景——实时聊天顾问与自定义行程解读。
# 输入是数据库中的会话/行程/画像与用户输入，输出可直接展示的中文文本或 None。
# 关键不变量：AI 只是增强，任何模型失败都必须回退到关键词/模板，落库、排期、广播不受影响。
# 事实优先：行程解读只允许模型引用引擎与工具给出的事实，禁止改写价格、天数与待确认项。
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent_core.llm import llm_client
from app.common.config import settings
from app.common.logging import get_logger
from app.models import AgentPersona, Trip, User
from app.profile.service import list_user_tags

log = get_logger(__name__)

# 模型不可用时的兜底话术：覆盖高频咨询主题，命中即返回，保持实时聊天在任何环境都能回复
FALLBACK_REPLIES = (
    ("预算", "收到，预算这块我帮你拆一下：交通约占 35%、住宿 30%、餐饮 20%，剩下留给门票和机动。"
             "你希望我按人均还是总价控制？"),
    ("酒店", "住宿我建议优先看「离地铁/景区步行 15 分钟内」的选项，旺季提前 7-10 天订价格更稳。"
             "需要我按亲子或情侣偏好筛一版吗？"),
    ("天气", "出行前 3 天我再帮你核对一次天气，雨天会把户外点位替换成室内备选，行程不用你手动改。"),
    ("交通", "城际交通建议优先高铁，市内用公共交通 + 打车补位；如果是早班机，我会把第一天的行程整体后移两小时。"),
    ("签证", "签证材料一般需要护照、照片、行程单和在读/在职证明，我可以在行程定稿后直接导出中英文版本。"),
    ("行程", "行程已经按「上午一个主景点、下午一个次景点」的节奏排了，避免来回折返。你想更紧凑还是更松弛？"),
)

DEFAULT_REPLY = "收到，我先记下你的需求。你可以补充出发地、天数、人数和预算，我会给你一版可直接出发的方案。"


def keyword_reply(text: str) -> str:
    """关键词兜底：命中第一条即返回，不命中给通用话术；用于模型未配置或调用失败时。"""
    for keyword, reply in FALLBACK_REPLIES:
        if keyword in text:
            return reply
    return DEFAULT_REPLY


def _persona_prompt(db: Session) -> str:
    """取启用中的话术风格作为顾问设定；运营未配置时返回空串，由默认提示词兜底。"""
    row = db.scalar(
        select(AgentPersona)
        .where(AgentPersona.status == 1, AgentPersona.deleted == 0)
        .order_by(AgentPersona.sort_no, AgentPersona.id)
    )
    return (row.system_prompt or "").strip() if row else ""


def advisor_context(db: Session, user: User) -> str:
    """组装聊天上下文：顾问设定 + 用户标签 + 最近三条行程。

    只取标签名与分数、行程标题与目的地这类粗粒度信息，既不把明细塞进提示词，
    也避免把手机号等敏感字段带到外部模型。
    """
    parts: list[str] = []
    persona = _persona_prompt(db)
    if persona:
        parts.append(f"顾问设定：{persona}")

    tags = list_user_tags(db, user.id)[:5]
    if tags:
        parts.append("用户标签：" + "、".join(
            f"{tag['tag_name']}（{float(tag['score']):.0f} 分）" for tag in tags
        ))

    trips = db.scalars(
        select(Trip)
        .where(Trip.user_id == user.id, Trip.deleted == 0)
        .order_by(Trip.updated_at.desc())
        .limit(3)
    ).all()
    if trips:
        parts.append("最近行程：" + "；".join(
            f"{trip.title}（{trip.day_count} 天，{trip.dest_cities or '目的地待定'}）"
            for trip in trips
        ))

    return "\n".join(parts) if parts else "暂无用户资料"


def advisor_reply(question: str, history: list[dict], context: str) -> tuple[str, str]:
    """生成顾问回复，返回 (回复文本, 来源)；来源用于日志与降级统计，取值为 LLM/RULE。

    关闭 ai_chat_enabled 时不发外部请求，直接走关键词，便于演示故障降级。
    """
    if settings.ai_chat_enabled:
        reply = llm_client.advisor_reply(question, history, context)
        if reply:
            return reply, "LLM"
    return keyword_reply(question), "RULE"


def _plan_facts(plan: dict, slots: dict[str, str] | None = None) -> str:
    """把 plan 压成给模型的事实清单：标题、天数、逐日要点、预算与待确认项。

    只摘前 7 天：长行程全部铺开既超出上下文预算，也会让回复变成流水账。
    """
    trip = plan.get("trip") or {}
    budget = plan.get("budget") or {}
    lines = [
        f"行程标题：{trip.get('title') or '未命名行程'}",
        f"天数：{trip.get('day_count', 0)} 天 {trip.get('night_count', 0)} 晚",
    ]
    if slots:
        wanted = [f"{key}={value}" for key, value in slots.items() if value]
        if wanted:
            lines.append("用户需求：" + "，".join(wanted))

    for day in (plan.get("days") or [])[:7]:
        poi = [item.get("ref_name") for item in day.get("items", [])
               if item.get("item_type") == "POI" and item.get("ref_name")]
        line = f"Day {day.get('day_index')}｜{day.get('city') or '待定'}｜{day.get('theme') or ''}"
        if poi:
            line += "｜景点：" + "、".join(poi)
        lines.append(line)

    total = float(budget.get("total") or 0)
    per_person = float(budget.get("per_person") or 0)
    lines.append(f"预算：合计 {total:.0f} 元，人均 {per_person:.0f} 元")
    budget_total = budget.get("budget_total")
    if budget_total:
        if budget.get("over_budget"):
            lines.append(f"预算约束：用户预算 {float(budget_total):.0f} 元，"
                         f"超出 {float(budget.get('over_amount') or 0):.0f} 元")
        else:
            lines.append(f"预算约束：用户预算 {float(budget_total):.0f} 元，在预算内")
    if plan.get("degrade_notes"):
        lines.append("待确认项：" + "；".join(plan["degrade_notes"][:4]))
    return "\n".join(lines)


def narrate_plan(plan: dict, slots: dict[str, str]) -> str | None:
    """用自然语言解读新建行程；模型不可用或返回空时返回 None，由调用方回退模板摘要。"""
    reply = llm_client.compose_reply(_plan_facts(plan, slots))
    return reply.strip() if reply else None


def narrate_adjustment(changes: list[str], plan: dict, base_total: float) -> str | None:
    """解读一次调整：说明改了什么、调整后费用与上一版差异；失败返回 None。"""
    budget = plan.get("budget") or {}
    total = float(budget.get("total") or 0)
    delta = total - float(base_total or 0)
    facts = [
        _plan_facts(plan),
        f"本次调整：{'；'.join(changes) if changes else '按最新指令局部重排'}",
        f"调整前费用：{float(base_total or 0):.0f} 元，调整后 {total:.0f} 元，变化 {delta:+.0f} 元",
    ]
    reply = llm_client.compose_reply("\n".join(facts))
    return reply.strip() if reply else None
