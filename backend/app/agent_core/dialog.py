# 对话编排：智能体的主入口，把「审核 → 意图 → 槽位 → 追问/建行程/调整 → 落库」串成一轮对话。
# 输入是用户文本与当前会话，输出 ChatResult（回复、意图、槽位、行程、工具调用、降级信息）。
# 关键不变量：槽位以数据库为准逐轮合并，本轮只覆盖显式提到的槽位；缺失必需槽位时只追问、不建行程。
# 顺序依赖：调用工具前必须先 commit，避免工具日志的独立事务与主事务抢写锁。
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.agent_core import ai_service
from app.agent_core.audit import audit_text
from app.agent_core.intent import INTENT_ADJUST, INTENT_CONSULT, INTENT_NEW, detect_intent
from app.agent_core.llm import llm_client
from app.agent_core.slots import (
    REQUIRED_SLOTS,
    SLOT_KEYS,
    ExtractedSlot,
    clarify_question,
    extract_slots,
    slot_label,
)
from app.common.config import settings
from app.common.errors import NotFoundError
from app.common.logging import get_logger
from app.common.request_log import get_trace_id
from app.itinerary.engine import MODE_TYPE, PlanInput, build_plan
from app.itinerary.service import (
    create_plan,
    current_version,
    replace_item,
    save_version,
    serialize_trip,
)
from app.itinerary.styles import DEFAULT_STYLES, get_style
from app.models import (
    Conversation,
    Message,
    RequirementSlot,
    TravelTips,
    Trip,
    TripDay,
    TripItem,
    TripVersion,
    User,
)
from app.tools.base import ToolRequest
from app.tools.gateway import collect

log = get_logger(__name__)

# 目的地别名：把省份/简称展开成具体城市，resolve_cities 依赖它做「云南 → 大理、丽江」这类映射
DEST_ALIASES = {
    "云南": ["大理", "丽江"],
    "滇": ["大理", "丽江"],
    "大理": ["大理"],
    "丽江": ["丽江"],
    "昆明": ["昆明"],
    "西双版纳": ["西双版纳"],
    "香格里拉": ["香格里拉"],
    "成都": ["成都"],
    "重庆": ["重庆"],
    "西安": ["西安"],
    "北京": ["北京"],
    "上海": ["上海"],
    "三亚": ["三亚"],
    "厦门": ["厦门"],
    "杭州": ["杭州"],
}


@dataclass
class ChatResult:
    """一轮对话的完整产物；前端据此渲染回复、槽位进度、行程卡片与降级提示。"""
    conversation_id: int
    intent: str
    reply: str
    slots: dict[str, str] = field(default_factory=dict)
    missing_slots: list[str] = field(default_factory=list)
    trip: dict | None = None
    tool_calls: list[dict] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    trace_id: str | None = None
    latency_ms: int = 0
    user_message_id: int | None = None
    assistant_message_id: int | None = None

    def as_dict(self) -> dict:
        """转接口响应字典；字段名即前端契约，增删需同步前端类型定义。"""
        return {
            "conversation_id": self.conversation_id,
            "intent": self.intent,
            "reply": self.reply,
            "slots": self.slots,
            "missing_slots": self.missing_slots,
            "trip": self.trip,
            "tool_calls": self.tool_calls,
            "degraded": self.degraded,
            "trace_id": self.trace_id,
            "latency_ms": self.latency_ms,
            "user_message_id": self.user_message_id,
            "assistant_message_id": self.assistant_message_id,
        }


def get_or_create_user(db: Session, open_id: str, nickname: str | None = None,
                       source: str = "APP") -> User:
    """按 open_id 取用户，不存在则建号；每次调用都刷新最近登录时间。

    只认 deleted=0 的行：被软删的用户会被当作新用户重建，避免复用脏数据。
    """
    user = db.scalar(select(User).where(User.open_id == open_id, User.deleted == 0))
    if not user:
        user = User(open_id=open_id, nickname=nickname or "旅行者", source=source, status=1)
        db.add(user)
        db.flush()
    user.last_login_at = datetime.now()
    if nickname:
        user.nickname = nickname
    return user


def create_conversation(db: Session, user: User, title: str | None = None) -> Conversation:
    """新建会话；标题先用占位，首次成功生成行程时会被行程标题替换。"""
    conversation = Conversation(user_id=user.id, title=title or "新的旅行规划", status=1, message_count=0)
    db.add(conversation)
    db.flush()
    return conversation


def _message(db: Session, conversation: Conversation, role: str, content: str,
             intent: str | None = None, stream_flag: int = 0, latency_ms: int = 0) -> Message:
    """追加一条消息并维护会话的消息数/最后活跃时间。

    seq 取当前最大值 +1 而非自增列，保证同一会话内严格连续，历史回放不会错序。
    token_count 用长度/2 粗估，只用于展示与统计，不参与计费。
    """
    seq = (db.scalar(
        select(func.max(Message.seq)).where(Message.conversation_id == conversation.id)
    ) or 0) + 1
    message = Message(
        conversation_id=conversation.id,
        seq=seq,
        role=role,
        content=content,
        content_type="MARKDOWN" if role == "ASSISTANT" else "TEXT",
        intent=intent,
        stream_flag=stream_flag,
        token_count=max(0, len(content) // 2),
        latency_ms=latency_ms,
    )
    db.add(message)
    db.flush()
    conversation.message_count = seq
    conversation.last_message_at = datetime.now()
    return message


def _load_slot_map(db: Session, conversation: Conversation) -> dict[str, RequirementSlot]:
    """把会话的槽位行读成 {槽位键: 行}，是后续合并与缺失判断的唯一数据源。"""
    rows = db.scalars(
        select(RequirementSlot).where(
            RequirementSlot.conversation_id == conversation.id,
            RequirementSlot.deleted == 0,
        )
    ).all()
    return {row.slot_key: row for row in rows}


def _upsert_slots(db: Session, conversation: Conversation,
                  extracted: dict[str, ExtractedSlot], trip_id: int | None = None) -> None:
    """把本轮抽取结果合并进会话槽位：已有行就地覆盖，没有则新增。

    覆盖规则：本轮显式提到的槽位无条件覆盖旧值（用户后说的为准），未提到的保持原样；
    这样「先问清出发地，再补目的地」的多轮补全才能逐轮累积。
    未知键直接丢弃，防止模型幻觉出系统不认识的槽位。
    """
    existing = _load_slot_map(db, conversation)
    for key, slot in extracted.items():
        if key not in SLOT_KEYS:
            continue
        required = 1 if key in REQUIRED_SLOTS else 0
        row = existing.get(key)
        if row:
            row.slot_value = slot.value
            row.value_type = slot.value_type
            row.filled_flag = 1 if slot.value else 0
            row.confidence = slot.confidence
            row.slot_source = slot.source
            row.required_flag = required
            if trip_id:
                row.trip_id = trip_id
        else:
            db.add(RequirementSlot(
                conversation_id=conversation.id,
                trip_id=trip_id,
                slot_key=key,
                slot_value=slot.value,
                value_type=slot.value_type,
                required_flag=required,
                filled_flag=1 if slot.value else 0,
                confidence=slot.confidence,
                slot_source=slot.source,
            ))
    db.flush()


def _slot_values(db: Session, conversation: Conversation) -> dict[str, str]:
    """把槽位行摊平成 {键: 值}，空值不返回；这是喂给 PlanInput 与前端展示的最终视图。"""
    return {
        row.slot_key: row.slot_value or ""
        for row in _load_slot_map(db, conversation).values()
        if row.slot_value
    }


def _missing(db: Session, conversation: Conversation) -> list[str]:
    """按 REQUIRED_SLOTS 顺序返回缺失的必需槽位；顺序即追问优先级。"""
    rows = _load_slot_map(db, conversation)
    return [key for key in REQUIRED_SLOTS if not rows.get(key) or not rows.get(key).filled_flag]


def _ask_clarify(db: Session, conversation: Conversation, key: str) -> None:
    """对缺失槽位发起追问：累加该槽位的追问次数，并落一条助手消息。

    ask_count 用于识别「问了多次仍不填」的僵局，前端可据此给出示例或转人工。
    """
    row = _load_slot_map(db, conversation).get(key)
    if row:
        row.ask_count = (row.ask_count or 0) + 1
    _message(db, conversation, "ASSISTANT", clarify_question(key), intent=INTENT_NEW)


def _parse_days(value: str) -> tuple[int, int]:
    """解析「X天Y晚」得到 (天数, 晚数)；只有数字时默认按天数算，缺省 3 天 2 晚。"""
    m = re.search(r"(\d+)\s*天\s*(\d+)\s*晚", value or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)", value or "")
    days = int(m.group(1)) if m else 3
    return days, max(0, days - 1)


def _number_of(value: str | None, default: float) -> float:
    """从槽位文本里取第一个数字：模型常返回「2人」「5000元」，规则侧只存纯数字。

    解析不到数字时返回默认值，避免脏槽位把排期与预算算崩。
    """
    match = re.search(r"\d+(?:\.\d+)?", value or "")
    return float(match.group()) if match else default


def resolve_cities(db: Session, raw: str) -> list[str]:
    """把用户填的目的地解析成城市列表，最多 3 个。

    优先按别名展开（省份/简称），命中多个别名时按出现位置排序；
    未命中别名再按分隔符切词，并用 TravelTips 里出现过的城市做校验，最后才原样兜底。
    """
    raw = raw.strip()
    if not raw:
        return []
    raw = raw.replace("省", "").replace("市", "")
    known = set(db.scalars(select(TravelTips.city).where(TravelTips.city.is_not(None))))
    hits: list[tuple[int, list[str]]] = []
    for alias, cities in DEST_ALIASES.items():
        index = raw.find(alias)
        if index >= 0:
            hits.append((index, cities))
    if hits:
        matched: list[str] = []
        # 按别名在原文中的位置排序，保证「先去大理再去丽江」的顺序不被字典顺序打乱
        for _, cities in sorted(hits, key=lambda hit: hit[0]):
            for city in cities:
                if city not in matched:
                    matched.append(city)
        return matched[:3]
    tokens = [t.strip() for t in re.split(r"[、/+,，和\s]+", raw) if t.strip()]
    # 若切出的词都不是已知城市，则退回原始切词结果，宁可交给下游降级也不丢用户输入
    tokens = [t for t in tokens if t in known] or tokens
    return tokens[:3] if tokens else [raw]


def _plan_input_from_slots(db: Session, slots: dict[str, str],
                           start_date: date | None = None) -> PlanInput | None:
    """把槽位组装成引擎入参；缺少出发地或目的地时返回 None，由调用方再追问。

    天数和人数在这里夹取到配置上限，防止用户输入极端值把排期与预算算爆。
    """
    if not slots.get("ORIGIN") or not slots.get("DEST"):
        return None
    days, _ = _parse_days(slots.get("NIGHTS", "3天2晚"))
    days = max(1, min(days, settings.max_day_count))
    people = int(_number_of(slots.get("PEOPLE"), 2))
    people = max(1, min(people, settings.max_people))
    budget = _number_of(slots.get("BUDGET"), 0.0) if slots.get("BUDGET") else None
    budget = budget if budget and budget > 0 else None
    taboos = [t for t in (slots.get("TABOO") or "").split(",") if t]
    return PlanInput(
        origin=slots["ORIGIN"],
        dest_cities=resolve_cities(db, slots["DEST"]),
        day_count=days,
        people=people,
        budget_total=budget,
        style_code=slots.get("STYLE") or "COMMON",
        transport_mode=slots.get("TRANSPORT") or None,
        taboos=taboos,
        start_date=start_date or (date.today() + timedelta(days=settings.default_start_offset_days)),
    )


def _tool_request(input_: PlanInput) -> ToolRequest:
    """把引擎入参裁剪成工具查询入参；工具不需要风格、预算等编排参数。"""
    return ToolRequest(
        origin=input_.origin,
        dest_cities=input_.dest_cities,
        day_count=input_.day_count,
        people=input_.people,
        transport_mode=input_.transport_mode,
        start_date=input_.start_date,
        taboos=input_.taboos,
    )


def _plan_summary(plan: dict) -> str:
    """把 plan 压缩成一段可读摘要：行程标题、前 6 天要点、预算结论与待确认项。"""
    trip = plan["trip"]
    budget = plan.get("budget") or {}
    lines = [
        f'已生成 **{trip["title"]}**，共 {trip["day_count"]} 天 {trip["night_count"]} 晚。',
        "",
    ]
    # 只展示前 6 天，长行程在对话里全部铺开反而难读，详情引导用户去行程面板
    for day in plan.get("days", [])[:6]:
        poi = [i["ref_name"] for i in day.get("items", []) if i.get("item_type") == "POI"]
        lines.append(f'- Day {day["day_index"]}｜{day.get("city")}｜{day.get("theme")}'
                     + (f'：{"、".join(poi)}' if poi else ""))
    lines.append("")
    budget_line = f'预算合计约 **{budget.get("total", 0):.0f} 元**（人均 {budget.get("per_person", 0):.0f} 元）'
    if budget.get("budget_total"):
        if budget.get("over_budget"):
            budget_line += f'，超出预算 {budget.get("over_amount", 0):.0f} 元。'
        else:
            budget_line += f'，在 {budget.get("budget_total", 0):.0f} 元预算内。'
    lines.append(budget_line)
    if plan.get("degrade_notes"):
        lines.append("")
        lines.append("信息待确认：" + "；".join(plan["degrade_notes"][:4]))
    lines.append("")
    lines.append("右侧可查看每日安排、手动编辑或导出；也可以继续对我说「加一天」「住得离景区近一点」。")
    return "\n".join(lines)


def _consult(db: Session, conversation: Conversation, text: str, slots: dict[str, str]) -> ChatResult:
    """咨询类回复：从 TravelTips 里按城市与关键词检索最多 3 条锦囊，不生成行程、不调工具。"""
    cities = [c for c in (slots.get("DEST") or "").replace("/", " ").replace("、", " ").split() if c]
    stmt = select(TravelTips).where(TravelTips.status == 1, TravelTips.deleted == 0)
    if cities:
        # 允许通用锦囊（city 为空）一起参与，避免小众目的地无内容可答
        stmt = stmt.where(or_(TravelTips.city.in_(cities), TravelTips.city.is_(None)))
    tips = db.scalars(stmt.limit(40)).all()
    keywords = [w for w in ("预约", "天气", "安全", "习俗", "交通", "美食", "门票", "签证", "避坑") if w in text]
    matched = [
        t for t in tips
        if not keywords or any(k in (t.title or "") + (t.content or "") + (t.tags or "") for k in keywords)
    ][:3]
    if not matched:
        # 关键词没命中时退回通用锦囊，保证咨询不会得到空回复
        matched = [t for t in tips if not t.city][:3]
    if matched:
        lines = ["根据旅行锦囊，给你这些建议：", ""]
        for t in matched:
            lines.append(f"- **{t.title}**：{t.content}")
        lines.append("")
        lines.append("需要我按这些建议生成一份行程吗？告诉我出发地、目的地和天数即可。")
    else:
        lines = ["暂时没有匹配的锦囊内容。你可以告诉我出发地、目的地和天数，我来生成完整行程。"]
    reply = "\n".join(lines)
    msg = _message(db, conversation, "ASSISTANT", reply, intent=INTENT_CONSULT)
    conversation.last_intent = INTENT_CONSULT
    return ChatResult(
        conversation_id=conversation.id,
        intent=INTENT_CONSULT,
        reply=reply,
        slots=slots,
        assistant_message_id=msg.id,
    )


def _trip_plan_input(db: Session, trip: Trip) -> PlanInput:
    """从已有行程（含当前版本内容）反推引擎入参，作为「调整」的基线。

    开始日期优先取当前版本快照里的值，取不到才留空由引擎默认。
    """
    version = current_version(db, trip)
    content = version.content_json or {}
    start = content.get("trip", {}).get("start_date")
    return PlanInput(
        origin=trip.origin_city or "",
        dest_cities=[c.strip() for c in (trip.dest_cities or "").split("/") if c.strip()],
        day_count=trip.day_count,
        people=trip.people_count or 2,
        budget_total=float(trip.budget_total) if trip.budget_total else None,
        style_code=trip.style_code,
        transport_mode=trip.transport_mode,
        taboos=[t for t in (trip.taboos or "").split(",") if t],
        start_date=date.fromisoformat(start) if start else None,
    )


def _plan_brief(input_: PlanInput) -> str:
    """把当前行程压成一句摘要，供调整解析消解「再慢一点」这类省略表达。"""
    return (
        f"{input_.origin} 出发，目的地 {'/'.join(input_.dest_cities) or '待定'}，"
        f"{input_.day_count} 天 {input_.day_count - 1} 晚，{input_.people} 人，"
        f"风格 {input_.style_code}，交通 {input_.transport_mode or '不限'}，"
        f"禁忌 {','.join(input_.taboos) or '无'}"
    )


def _as_int(value: object) -> int:
    """把模型返回的数字收敛成整数：兼容 int/float/数字字符串，非法值按 0 处理。"""
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _apply_llm_adjustment(input_: PlanInput, data: dict, changes: list[str]) -> bool:
    """把模型解析出的受控字段写回 PlanInput，返回是否真的产生了调整。

    只接受白名单字段：天数夹到 [2, max_day_count]，风格与交通方式必须命中枚举，
    城市只做去空白与去重，不做别名解析，保持与规则路径一致的可解释性。
    """
    applied = False
    # 单项先夹到 [0, max_day_count]，避免模型给出负数天数把「加」变成「减」
    add = max(0, min(settings.max_day_count, _as_int(data.get("add_days"))))
    remove = max(0, min(settings.max_day_count, _as_int(data.get("remove_days"))))
    delta = add - remove
    if delta:
        new_days = max(2, min(settings.max_day_count, input_.day_count + delta))
        if new_days != input_.day_count:
            input_.day_count = new_days
            changes.append(f"行程调整到 {new_days} 天 {new_days - 1} 晚")
            applied = True

    for raw_city in data.get("add_cities") or []:
        city = str(raw_city).strip()
        if city and city not in input_.dest_cities:
            input_.dest_cities.append(city)
            changes.append(f"增加目的地「{city}」")
            applied = True

    removed = {str(city).strip() for city in data.get("drop_cities") or [] if str(city).strip()}
    if removed:
        kept = [city for city in input_.dest_cities if city not in removed]
        # 至少保留一个目的地，否则引擎无法分天排期
        if kept and len(kept) != len(input_.dest_cities):
            input_.dest_cities = kept
            changes.append("去掉目的地：" + "、".join(sorted(removed)))
            applied = True

    if data.get("near_scenic") and not input_.near_scenic:
        input_.near_scenic = True
        changes.append("住宿改为优先靠近景区")
        applied = True

    if data.get("local_food") and not input_.local_food:
        input_.local_food = True
        changes.append("餐饮优先本地必吃与特色菜")
        applied = True

    for raw_taboo in data.get("add_taboos") or []:
        taboo = str(raw_taboo).strip()
        if taboo and taboo not in input_.taboos:
            input_.taboos.append(taboo)
            changes.append(f"新增禁忌「{taboo}」")
            applied = True

    style = str(data.get("style_code") or "").strip().upper()
    if style in DEFAULT_STYLES and style != input_.style_code:
        input_.style_code = style
        changes.append(f"行程风格切换为{style}")
        applied = True

    mode = str(data.get("transport_mode") or "").strip()
    if mode in MODE_TYPE and mode != input_.transport_mode:
        input_.transport_mode = mode
        changes.append(f"出行方式改为{mode}")
        applied = True

    # 预算默认值用 0 兜底：旧行程没设过预算时不能拿 None 参与比较
    budget = _as_int(data.get("budget_total"))
    if budget > 0 and budget != (input_.budget_total or 0):
        input_.budget_total = float(budget)
        changes.append(f"总预算改为 {budget} 元")
        applied = True

    people = _as_int(data.get("people"))
    if people > 0:
        people = max(1, min(people, settings.max_people))
        if people != input_.people:
            input_.people = people
            changes.append(f"出行人数改为 {people} 人")
            applied = True

    return applied


# 条目级替换：命中「把第 2 天的天涯海角换成南山寺」这类指令，直接改条目而不整体重排
_ITEM_REPLACE_RE = re.compile(
    r"(?:帮我|请|麻烦)?\s*(?:把|将)?\s*"
    r"(?:第\s*([一二三四五六七八九十两\d]+)\s*天\s*(?:的|中)?\s*)?"
    r"([\u4e00-\u9fa5A-Za-z0-9]{2,20})\s*"
    r"(?:换成|替换成|替换为|改为|改成)\s*"
    r"([\u4e00-\u9fa5A-Za-z0-9]{2,20})"
)
# 这些词后面接「改成 X」属于粗粒度字段，不能被当成条目名称
_GRANULAR_WORDS = ("预算", "总预算", "人数", "价格", "总价", "风格", "交通", "天数", "出发地")
_DAY_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _day_index_of(raw: str | None) -> int | None:
    """把「二」「3」「十二」这类天序号转成整数，认不出就返回 None 表示不限定。"""
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    if raw == "十":
        return 10
    if len(raw) == 2 and raw[0] == "十":
        return 10 + _DAY_CN.get(raw[1], 0)
    if len(raw) == 2 and raw[1] == "十":
        return _DAY_CN.get(raw[0], 0) * 10
    return _DAY_CN.get(raw)


def _current_items(db: Session, trip: Trip) -> list[tuple[int, int, str]]:
    """取当前生效版本的全部条目，返回 (item_id, day_index, ref_name) 供按名称定位。"""
    rows = db.execute(
        select(TripItem.id, TripDay.day_index, TripItem.ref_name)
        .join(TripDay, TripDay.id == TripItem.trip_day_id)
        .join(TripVersion, TripVersion.id == TripDay.trip_version_id)
        .where(
            TripVersion.trip_id == trip.id,
            TripVersion.current_flag == 1,
            TripDay.deleted == 0,
            TripItem.deleted == 0,
        )
    ).all()
    return [(row[0], row[1], row[2] or "") for row in rows]


def _apply_item_replacement(db: Session, trip: Trip, text: str) -> tuple[dict, str] | None:
    """识别条目级替换并直接落新版本；命中返回 (行程快照, 变更说明)。

    未命中返回 None，由调用方回落到「天数/预算/人数」那套粗粒度重排。
    只处理景点类条目：酒店替换有独立接口，预算人数由 _apply_rule_budget_people 负责。
    """
    m = _ITEM_REPLACE_RE.search(text)
    if not m:
        return None
    raw_day, from_name, to_name = m.group(1), m.group(2).strip(), m.group(3).strip()
    # 「预算改成 12000」也符合 A 改成 B 的形状，必须先排除粗粒度字段与纯数字目标
    if from_name in _GRANULAR_WORDS or to_name.isdigit():
        return None
    if any(k in from_name for k in ("酒店", "住宿", "房间")):
        return None
    candidates = [
        (item_id, day_index, name)
        for item_id, day_index, name in _current_items(db, trip)
        if from_name in name or name in from_name
    ]
    if not candidates:
        return None
    day_index = _day_index_of(raw_day)
    if day_index:
        # 指定了天就优先当天，当天找不到再退回全局第一个匹配，避免误伤同名的其他天
        candidates = [c for c in candidates if c[1] == day_index] or candidates
    item_id, _, matched_name = candidates[0]
    trip_dict = replace_item(db, trip, item_id, to_name)
    return trip_dict, f"已把「{matched_name}」换成「{to_name}」"


def _apply_rule_budget_people(input_: PlanInput, text: str, changes: list[str]) -> bool:
    """关键词兜底：识别「预算改成 1 万」「3 个人」这类预算与人数调整。

    模型路径与规则路径都会调用；只在新值与当前值不同时才写回并记变更，
    因此模型已解析出的字段不会被重复记录，模型只认出部分字段时也不会漏项。
    """
    applied = False
    # 单位可选：万/w 记 1 万，千/k 记 1 千；未写单位按元处理
    m = re.search(
        r"预算\s*(?:总(?:额|共)?\s*)?(?:改|调|变|设|增加|提高|上调|降|减|降低|下调)?\s*"
        r"(?:成|为|到|至)?\s*([0-9]+(?:\.[0-9]+)?)\s*(万|千|[wWkK])?",
        text,
    )
    if m:
        unit = (m.group(2) or "").lower()
        value = float(m.group(1)) * {"万": 10000, "w": 10000, "千": 1000, "k": 1000}.get(unit, 1)
        if value > 0 and value != (input_.budget_total or 0):
            input_.budget_total = value
            changes.append(f"总预算改为 {value:.0f} 元")
            applied = True

    # 人数要求带「改/调/一共」等前置词，避免把「住 2 人间」误判成人数调整
    m = re.search(
        r"(?:人数|一共|总共|我们|出行)\s*(?:改|调|变|设|增加|加到|减到)?\s*(?:成|为|到|至)?\s*"
        r"([0-9]+)\s*(?:个)?人",
        text,
    ) or re.search(r"(?:改|调|变|设)(?:成|为|到|至)\s*([0-9]+)\s*(?:个)?人", text)
    if m:
        people = max(1, min(_as_int(m.group(1)), settings.max_people))
        if people != input_.people:
            input_.people = people
            changes.append(f"出行人数改为 {people} 人")
            applied = True
    return applied


def _apply_adjustment(db: Session, trip: Trip, text: str) -> tuple[PlanInput, list[str]]:
    """识别调整指令并改写 PlanInput，返回 (新入参, 变更说明列表)。

    优先让模型解析自然语言，失败或没有识别出有效字段时回退关键词规则；
    两条路径互斥执行，避免同一句「加一天」被模型与规则各加一次。
    可调整字段：天数、目的地、住宿偏好、禁忌、风格、交通、总预算、人数；
    预算与人数在两条路径上都会再兜底一次，同值不重复记变更。
    """
    input_ = _trip_plan_input(db, trip)
    changes: list[str] = []
    data = llm_client.analyse_adjustment(text, _plan_brief(input_))
    if data and _apply_llm_adjustment(input_, data, changes):
        # 模型可能只认出天数这类字段，预算与人数用规则补一遍避免漏项
        _apply_rule_budget_people(input_, text, changes)
        return input_, changes

    m = re.search(r"(?:加|多|增加)\s*([一二三四五六七八九十两\d]+)?\s*天\s*([\u4e00-\u9fa5]{2,8})?", text)
    if m and any(k in text for k in ("加", "多", "增加")):
        # 目前固定只加 1 天，用户说「加三天」也只加 1 天，属于已知简化
        add = 1
        input_.day_count += add
        changes.append(f"行程延长到 {input_.day_count} 天 {input_.day_count - 1} 晚")
        city = (m.group(2) or "").strip()
        if city and city not in input_.dest_cities:
            input_.dest_cities.append(city)
            changes.append(f"增加目的地「{city}」")
    m = re.search(r"(?:减|少|缩短)\s*([一二三四五六七八九十两\d]+)?\s*天", text)
    if m:
        # 保底 2 天，避免减到 1 天后往返交通占满、没有游玩时间
        input_.day_count = max(2, input_.day_count - 1)
        changes.append(f"行程缩短到 {input_.day_count} 天 {input_.day_count - 1} 晚")
    if any(k in text for k in ("住得离景区近", "住近", "靠近景区", "离景区近")):
        input_.near_scenic = True
        changes.append("住宿改为优先靠近景区")
    if any(k in text for k in ("不要购物", "不购物", "别安排购物", "拒绝购物")):
        if "不购物" not in input_.taboos:
            input_.taboos.append("不购物")
        changes.append("全程不安排购物点")
    if any(k in text for k in ("当地特色", "本地特色", "必吃", "特色美食")):
        input_.local_food = True
        changes.append("餐饮优先本地必吃与特色菜")
    if any(k in text for k in ("恐高", "怕高")):
        if "恐高" not in input_.taboos:
            input_.taboos.append("恐高")
        changes.append("避开高海拔与索道类景点")
    if any(k in text for k in ("不吃辣", "忌辣", "清淡")):
        if "不吃辣" not in input_.taboos:
            input_.taboos.append("不吃辣")
        changes.append("餐饮标注不吃辣")
    _apply_rule_budget_people(input_, text, changes)
    return input_, changes


def _prepare_extraction(text: str, history: list[str], has_trip: bool) -> tuple[str, dict[str, ExtractedSlot]]:
    """双路径抽取：规则先出结果，模型可用时再补意图与缺失槽位。

    合并规则：模型可覆盖意图；槽位只补规则没抽到的键，规则命中优先，避免模型把明确的数字改错。
    模型给出的槽位置信度统一记 0.88 且来源标 LLM，便于事后区分责任路径。
    """
    intent, _ = detect_intent(text, has_trip)
    slots = extract_slots(text)
    data = llm_client.analyse(text, history)
    if data:
        llm_intent = data.get("intent")
        if llm_intent in (INTENT_NEW, INTENT_ADJUST, INTENT_CONSULT):
            intent = llm_intent
        raw_slots = data.get("slots") or {}
        if isinstance(raw_slots, dict):
            for key, value in raw_slots.items():
                if key in SLOT_KEYS and key not in slots and value not in (None, ""):
                    value_type = "NUMBER" if key in ("PEOPLE", "BUDGET") else "TEXT"
                    slots[key] = ExtractedSlot(key, str(value), value_type, 0.88, "LLM")
    return intent, slots


def _tool_trace_id(conversation: Conversation) -> str:
    """工具链 trace_id 优先复用请求级 trace_id，让访问日志与工具日志能对上同一条链路；
    定时任务等非请求上下文的 trace 为 "-"，退化为「TRACE+时间+会话号」。"""
    trace = get_trace_id()
    if trace and trace != "-":
        return trace
    return f"TRACE{datetime.now():%Y%m%d%H%M%S}{conversation.id}"


def handle_message(db: Session, conversation: Conversation, user: User, text: str,
                   start_date: date | None = None, stream: bool = False) -> ChatResult:
    started = time.perf_counter()
    text = (text or "").strip()
    if not text:
        raise NotFoundError("消息内容不能为空")

    passed, risk = audit_text(db, text, "MESSAGE", conversation_id=conversation.id)
    user_msg = _message(db, conversation, "USER", text)
    history = [
        m.content or ""
        for m in db.scalars(
            select(Message).where(Message.conversation_id == conversation.id, Message.deleted == 0)
            .order_by(Message.seq.desc()).limit(8)
        ).all()
    ][::-1]

    if not passed:
        reply = "这条消息包含不适内容，已被拦截。请调整表述后重试。"
        msg = _message(db, conversation, "ASSISTANT", reply, intent=conversation.last_intent)
        return ChatResult(
            conversation_id=conversation.id, intent="BLOCKED", reply=reply,
            assistant_message_id=msg.id, user_message_id=user_msg.id,
        )

    has_trip = bool(conversation.current_trip_id)
    intent, extracted = _prepare_extraction(text, history, has_trip)
    if extracted:
        _upsert_slots(db, conversation, extracted)
    slots = _slot_values(db, conversation)

    if intent == INTENT_CONSULT and not extracted:
        result = _consult(db, conversation, text, slots)
        result.slots = slots
        result.user_message_id = user_msg.id
        result.latency_ms = int((time.perf_counter() - started) * 1000)
        return result

    if intent == INTENT_ADJUST and conversation.current_trip_id:
        trip = db.scalar(select(Trip).where(Trip.id == conversation.current_trip_id, Trip.deleted == 0))
        if not trip:
            conversation.current_trip_id = None
            has_trip = False
        else:
            # 先试条目级替换（换景点），命中就直接改条目，不再整体重排
            replaced = _apply_item_replacement(db, trip, text)
            if replaced:
                trip_dict, summary = replaced
                conversation.last_intent = INTENT_ADJUST
                total = float((trip_dict.get("budget") or {}).get("total") or 0)
                reply = (
                    f"{summary}。\n\n当前版本 v{trip.current_version_no}，"
                    f"费用约 **{total:.0f} 元**。"
                )
                msg = _message(db, conversation, "ASSISTANT", reply, intent=INTENT_ADJUST)
                db.commit()
                return ChatResult(
                    conversation_id=conversation.id,
                    intent=INTENT_ADJUST,
                    reply=reply,
                    slots=_slot_values(db, conversation),
                    trip=trip_dict,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    user_message_id=user_msg.id,
                    assistant_message_id=msg.id,
                )
            input_, changes = _apply_adjustment(db, trip, text)
            # 槽位与实际入参保持一致：用户改过哪项就回写哪项，避免会话摘要还显示旧预算
            slot_updates: dict[str, ExtractedSlot] = {}
            if input_.day_count != trip.day_count:
                slot_updates["NIGHTS"] = ExtractedSlot(
                    "NIGHTS", f"{input_.day_count}天{input_.day_count - 1}晚", "TEXT", 0.9, "USER_INPUT"
                )
            if input_.taboos:
                slot_updates["TABOO"] = ExtractedSlot(
                    "TABOO", ",".join(input_.taboos), "LIST", 0.9, "USER_INPUT"
                )
            if input_.budget_total and float(input_.budget_total) != float(trip.budget_total or 0):
                slot_updates["BUDGET"] = ExtractedSlot(
                    "BUDGET", f"{input_.budget_total:.0f}", "NUMBER", 0.9, "USER_INPUT"
                )
            if input_.people != trip.people_count:
                slot_updates["PEOPLE"] = ExtractedSlot(
                    "PEOPLE", str(input_.people), "NUMBER", 0.9, "USER_INPUT"
                )
            if slot_updates:
                _upsert_slots(db, conversation, slot_updates, trip_id=trip.id)
            slots = _slot_values(db, conversation)
            # 先持久化本轮消息与槽位，避免工具日志写入与主事务争抢写锁
            db.commit()
            tools = collect(_tool_request(input_), _tool_trace_id(conversation), conversation.id, trip.id)
            style = get_style(db, input_.style_code)
            plan = build_plan(input_, tools, style)
            base = current_version(db, trip)
            # 先让模型解读，再落版本：模型调用可能耗时十几秒，不能把写事务一直挂在这里
            ai_reply = ai_service.narrate_adjustment(changes, plan, float(base.total_cost or 0))
            summary = "；".join(changes) if changes else "按最新指令局部重排"
            save_version(db, trip, plan, "CHAT_ADJUST", summary, base_version_id=base.id)
            trip.degrade_flag = 1 if plan.get("degrade_flag") else 0
            conversation.current_trip_id = trip.id
            conversation.last_intent = INTENT_ADJUST
            _upsert_slots(db, conversation, {
                "STYLE": ExtractedSlot("STYLE", input_.style_code, "TEXT", 0.8, "DEFAULT")
            }, trip_id=trip.id)
            budget = plan.get("budget") or {}
            delta = budget.get("total", 0) - float(base.total_cost or 0)
            reply = (
                f"已按你的要求调整：{'；'.join(changes) if changes else '重新排布行程'}。\n\n"
                f"当前版本 v{trip.current_version_no} 费用约 **{budget.get('total', 0):.0f} 元**"
                + (f"（较上一版 {'+' if delta >= 0 else ''}{delta:.0f} 元）" if delta else "")
                + "。\n"
            )
            if plan.get("degrade_notes"):
                reply += "待确认：" + "；".join(plan["degrade_notes"][:3]) + "。"
            # AI 解读优先，模型不可用时保留上面的模板文案，数字仍以引擎结果为准
            reply = ai_reply or reply
            msg = _message(db, conversation, "ASSISTANT", reply, intent=INTENT_ADJUST)
            serialized = serialize_trip(db, trip)
            return ChatResult(
                conversation_id=conversation.id,
                intent=INTENT_ADJUST,
                reply=reply,
                slots=slots,
                trip=serialized,
                tool_calls=tools.calls,
                degraded=tools.degraded_types,
                trace_id=tools.trace_id,
                latency_ms=int((time.perf_counter() - started) * 1000),
                user_message_id=user_msg.id,
                assistant_message_id=msg.id,
            )

    missing = _missing(db, conversation)
    if missing:
        _ask_clarify(db, conversation, missing[0])
        conversation.last_intent = INTENT_NEW
        reply = clarify_question(missing[0])
        slots = _slot_values(db, conversation)
        assistant = db.scalar(
            select(Message).where(Message.conversation_id == conversation.id).order_by(Message.seq.desc())
        )
        return ChatResult(
            conversation_id=conversation.id, intent=INTENT_NEW, reply=reply, slots=slots,
            missing_slots=missing, user_message_id=user_msg.id,
            assistant_message_id=assistant.id if assistant else None,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    input_ = _plan_input_from_slots(db, slots, start_date)
    if not input_ or not input_.dest_cities:
        reply = "我还需要确认一下目的地，能告诉我具体城市或省份吗？"
        msg = _message(db, conversation, "ASSISTANT", reply, intent=INTENT_NEW)
        return ChatResult(
            conversation_id=conversation.id, intent=INTENT_NEW, reply=reply, slots=slots,
            missing_slots=["DEST"], user_message_id=user_msg.id, assistant_message_id=msg.id,
        )

    # 先持久化本轮消息与槽位，避免工具日志写入与主事务争抢写锁
    db.commit()
    tools = collect(_tool_request(input_), _tool_trace_id(conversation), conversation.id, None)
    style = get_style(db, input_.style_code)
    plan = build_plan(input_, tools, style)
    # 先让模型解读，再落库：模型调用可能耗时十几秒，不能把写事务一直挂在这里
    ai_reply = ai_service.narrate_plan(plan, slots)
    trip = create_plan(db, user.id, conversation.id, plan)
    conversation.current_trip_id = trip.id
    conversation.last_intent = INTENT_NEW
    if not conversation.title or conversation.title == "新的旅行规划":
        conversation.title = plan["trip"]["title"]
    _upsert_slots(db, conversation, {
        "STYLE": ExtractedSlot("STYLE", input_.style_code, "TEXT", 0.8, "DEFAULT")
    }, trip_id=trip.id)

    # 优先用 AI 解读行程，模型不可用时回退模板摘要
    reply = ai_reply or _plan_summary(plan)
    msg = _message(
        db, conversation, "ASSISTANT", reply, intent=INTENT_NEW,
        stream_flag=1 if stream else 0, latency_ms=int((time.perf_counter() - started) * 1000),
    )
    return ChatResult(
        conversation_id=conversation.id,
        intent=INTENT_NEW,
        reply=reply,
        slots=slots,
        trip=serialize_trip(db, trip),
        tool_calls=tools.calls,
        degraded=tools.degraded_types,
        trace_id=tools.trace_id,
        latency_ms=int((time.perf_counter() - started) * 1000),
        user_message_id=user_msg.id,
        assistant_message_id=msg.id,
    )


def conversation_detail(db: Session, conversation: Conversation) -> dict:
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation.id, Message.deleted == 0)
        .order_by(Message.seq)
    ).all()
    slots = _load_slot_map(db, conversation)
    trip = None
    if conversation.current_trip_id:
        trip_row = db.scalar(
            select(Trip).where(Trip.id == conversation.current_trip_id, Trip.deleted == 0)
        )
        if trip_row:
            trip = serialize_trip(db, trip_row)
    return {
        "id": conversation.id,
        "user_id": conversation.user_id,
        "title": conversation.title,
        "last_intent": conversation.last_intent,
        "status": conversation.status,
        "current_trip_id": conversation.current_trip_id,
        "message_count": conversation.message_count,
        "messages": [
            {
                "id": m.id,
                "seq": m.seq,
                "role": m.role,
                "content": m.content,
                "content_type": m.content_type,
                "intent": m.intent,
                "stream_flag": m.stream_flag,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in messages
        ],
        "slots": {
            key: {
                "value": row.slot_value,
                "label": slot_label(key),
                "required": bool(row.required_flag),
                "filled": bool(row.filled_flag),
                "confidence": float(row.confidence) if row.confidence is not None else None,
                "ask_count": row.ask_count,
            }
            for key, row in slots.items()
        },
        "missing_slots": _missing(db, conversation),
        "trip": trip,
    }
