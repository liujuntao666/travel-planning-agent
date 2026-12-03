# 意图识别（规则路径）：位于 handle_message 收到文本后的第一步，决定后续走咨询 / 调整 / 新建。
# 输入是用户文本 + 当前会话是否已有行程，输出 (意图, 置信度)。
# 设计取舍：规则先行、零依赖、可解释，作为大模型不可用时的兜底；
# 置信度只用于观测与降级判断，调用方并不据此分流，真正分流靠 intent 取值本身。
import re

INTENT_NEW = "NEW_PLAN"
INTENT_ADJUST = "ADJUST"
INTENT_CONSULT = "CONSULT"

# 三类关键词表有重叠，判定顺序即优先级，改动顺序会直接改变意图归属
ADJUST_WORDS = (
    "加一天", "多加", "多待", "减少", "少住", "改成", "换成", "替换", "不要", "别安排",
    "住得", "住近", "酒店换", "重排", "重新排", "调整", "删除", "去掉", "换成", "提前",
    "晚点", "往后", "往前", "加个", "增加", "改到", "换一家", "离景区",
)
CONSULT_WORDS = (
    "怎么", "如何", "有什么", "推荐", "注意", "攻略", "签证", "天气", "适合", "需要",
    "门票", "开放时间", "必吃", "习俗", "安全吗", "值得", "贵不贵", "预约", "带什么",
)
PLAN_WORDS = ("出发", "去", "行程", "规划", "玩", "自由行", "度假", "预算", "天", "晚")


def detect_intent(text: str, has_active_trip: bool) -> tuple[str, float]:
    """三类意图：新规划 / 调整 / 咨询（NFR-02）。

    判定按顺序短路：先看「调整类词 + 已有行程」，再动词兜底，再问句咨询，最后按是否有行程收尾。
    注意 has_active_trip 是硬门槛：没有行程时任何调整措辞都只能落到新规划。
    """
    # 强调整词优先，且必须已有行程，否则「不要」这类词会把新建需求误判成调整
    if any(w in text for w in ADJUST_WORDS) and has_active_trip:
        return INTENT_ADJUST, 0.94
    # 弱信号：单个调整动词，置信度刻意低于强词，便于观测规则命中质量
    if re.search(r"(加|减|改|换|删|调整|重排)", text) and has_active_trip:
        return INTENT_ADJUST, 0.88
    # 问句且带咨询词才算咨询，避免「去大理怎么玩」被问号劫持成纯咨询
    if text.strip().endswith(("?", "？")) and any(w in text for w in CONSULT_WORDS):
        return INTENT_CONSULT, 0.9
    # 带规划关键词（出发/预算/行程）时不做咨询判定，保证「预算多少」能进入建行程流程
    if any(w in text for w in CONSULT_WORDS) and not any(w in text for w in ("出发", "预算", "行程")):
        return INTENT_CONSULT, 0.82
    if re.search(r"(?:从|由).{1,8}(?:出发|去)", text) or any(w in text for w in PLAN_WORDS):
        return INTENT_NEW, 0.9
    # 兜底：有行程默认视为调整，无行程默认新建；两者置信度都低，属于「猜」的分支
    if has_active_trip:
        return INTENT_ADJUST, 0.65
    return INTENT_NEW, 0.6
