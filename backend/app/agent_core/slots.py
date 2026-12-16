# 槽位抽取（规则路径）：把用户自然语言拆成八类结构化需求，供追问与行程引擎消费。
# 输入是单条用户文本，输出 {槽位键: ExtractedSlot}；只输出「本轮明确提到」的槽位，不做补默认值。
# 关键不变量：ORIGIN/DEST/NIGHTS 是必需槽位，缺失由 dialog 触发追问；其余为可选，缺失时引擎用默认值兜底。
import re
from dataclasses import dataclass

SLOT_KEYS = ("ORIGIN", "DEST", "NIGHTS", "PEOPLE", "BUDGET", "STYLE", "TRANSPORT", "TABOO")
# 顺序即追问顺序：先问出发地，再目的地，最后天数，符合用户表达习惯，也避免一次抛太多问题
REQUIRED_SLOTS = ("ORIGIN", "DEST", "NIGHTS")

CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
NUM_CHARS = "0-9零一二三四五六七八九十两"
NUM_RE = rf"[{NUM_CHARS}]+"

# 风格关键词按顺序匹配、命中即停：越靠前的风格优先级越高，同一句里出现多个时取第一个
STYLE_KEYWORDS = (
    ("RELAX", ("休闲", "不累", "放松", "慢节奏", "躺平", "轻松")),
    ("COUPLE", ("情侣", "二人世界", "蜜月", "浪漫")),
    ("KIDS", ("亲子", "带娃", "带孩子", "小朋友")),
    ("FAMILY", ("家庭", "一家老小", "父母", "老人")),
    ("HIKE", ("徒步", "爬山", "户外", "登山")),
    ("PHOTO", ("摄影", "拍照", "出片", "机位", "日出", "日落")),
    ("FOOD", ("美食", "吃货", "小吃", "吃遍", "当地特色")),
)

# 出行方式与禁忌同样是「命中即停」，禁忌例外：禁忌允许同时命中多个，最终用逗号拼接
TRANSPORT_KEYWORDS = (
    ("飞机优先", ("飞机", "航班", "坐飞机", "飞过去")),
    ("高铁优先", ("高铁", "动车", "坐高铁")),
    ("火车优先", ("火车", "卧铺", "硬座")),
    ("自驾", ("自驾", "开车", "租车")),
    ("公交优先", ("公交", "大巴", "客车")),
)

TABOO_KEYWORDS = (
    ("不吃辣", ("不吃辣", "忌辣", "不能吃辣", "不要辣")),
    ("清真", ("清真", "穆斯林")),
    ("素食", ("素食", "吃素")),
    ("恐高", ("恐高", "怕高")),
    ("不购物", ("不要购物", "不购物", "别安排购物", "拒绝购物", "不去购物店")),
)

DEST_SUFFIXES = ("旅游", "旅行", "自由行", "玩", "游玩", "度假", "转转", "逛逛")


@dataclass
class ExtractedSlot:
    """单个槽位的一次抽取结果；confidence 与 source 用于区分规则/模型来源并支持后续覆盖判断。"""
    key: str
    value: str
    value_type: str = "TEXT"
    confidence: float = 0.85
    source: str = "EXTRACT"


def cn_to_int(text: str) -> int | None:
    """中文数字转整数，支持「十二」「二十」「两」等写法；无法识别返回 None。

    只覆盖 0-99 量级的常见说法（天数、人数），不追求通用中文数字解析。
    """
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    # 含「十」时按左右拆分：左为十位（缺省视为 1），右为个位
    if "十" in text:
        left, _, right = text.partition("十")
        tens = CN_NUM.get(left, 1) if left else 1
        ones = CN_NUM.get(right, 0) if right else 0
        return tens * 10 + ones
    total = 0
    for ch in text:
        if ch in CN_NUM:
            total = total * 10 + CN_NUM[ch]
        else:
            return None
    return total


def _clean_city(raw: str) -> str:
    """截断到第一个标点，并去掉「旅游/自由行」等后缀；后缀不单独成词，避免把「去玩」当成城市。"""
    value = re.split(r"[\s，。,.!！?？、；;：:]", raw.strip())[0]
    for suffix in DEST_SUFFIXES:
        if value.endswith(suffix) and len(value) > len(suffix):
            value = value[: -len(suffix)]
    return value


def extract_slots(text: str) -> dict[str, ExtractedSlot]:
    """规则抽取八类需求要素；LLM 可用时由 llm.py 再做一次结构化补全。

    各槽位独立匹配、互不短路，因此一句话可同时带出多个槽位；
    同一槽位只保留首个命中结果，不处理「改成 5 天又改回 3 天」这类句内自相矛盾。
    """
    result: dict[str, ExtractedSlot] = {}

    # 出发地：优先「从 X 出发/去」句式，其次句首省略介词的「成都出发」，最后显式「出发地：X」
    m = re.search(r"(?:从|由)\s*([\u4e00-\u9fa5]{2,8}?)\s*(?:出发|启程|走|去|到)", text)
    if not m:
        # 口语常省略「从」：「成都出发去三亚」；只认句首，避免把「明天出发」当成城市
        m = re.search(r"^([\u4e00-\u9fa5]{2,6})\s*(?:出发|启程)", text)
    if not m:
        m = re.search(r"出发地\s*[:：]?\s*([\u4e00-\u9fa5]{2,8})", text)
    if m:
        result["ORIGIN"] = ExtractedSlot("ORIGIN", _clean_city(m.group(1)), "TEXT", 0.96)

    # 目的地：惰性上限 16 字，允许「大理丽江」这类连写；清洗后再判断是否为空
    m = re.search(r"(?:去|到|前往|想去|目的地\s*[:：]?)\s*([\u4e00-\u9fa5]{2,16})", text)
    if m:
        dest = _clean_city(m.group(1))
        if dest:
            result["DEST"] = ExtractedSlot("DEST", dest, "TEXT", 0.93)

    # 天数三档降级匹配：先「X天Y晚」，再「X天/X日游」，最后只有「Y晚」时反推天数=晚数+1
    m = re.search(rf"({NUM_RE})\s*天\s*({NUM_RE})\s*晚", text)
    if m:
        days, nights = cn_to_int(m.group(1)), cn_to_int(m.group(2))
        if days and nights is not None:
            result["NIGHTS"] = ExtractedSlot("NIGHTS", f"{days}天{nights}晚", "TEXT", 0.98)
    else:
        m = re.search(rf"({NUM_RE})\s*(?:天|日游)", text)
        if m:
            days = cn_to_int(m.group(1))
            if days:
                result["NIGHTS"] = ExtractedSlot("NIGHTS", f"{days}天{days - 1}晚", "TEXT", 0.9)
        else:
            m = re.search(rf"({NUM_RE})\s*晚", text)
            if m:
                nights = cn_to_int(m.group(1))
                if nights:
                    result["NIGHTS"] = ExtractedSlot("NIGHTS", f"{nights + 1}天{nights}晚", "TEXT", 0.85)

    # 人数：数字优先；没有数字时用「情侣/一家三口」等语义线索兜底
    m = re.search(rf"({NUM_RE})\s*(?:个)?\s*人", text)
    people = cn_to_int(m.group(1)) if m else None
    if not people:
        if any(k in text for k in ("情侣", "二人世界", "两个人", "俩")):
            people = 2
        elif "一家三口" in text:
            people = 3
    if people:
        result["PEOPLE"] = ExtractedSlot("PEOPLE", str(people), "NUMBER", 0.95)

    # 预算：支持「万」单位；「人均」时乘以人数换算成总预算，保证下游 BUDGET 恒为总额
    m = re.search(r"(?:预算|总预算|花费)\s*(?:是|为|在|大概|约)?\s*(\d+(?:\.\d+)?)\s*(万)?", text)
    per_capita = "人均" in text
    if m:
        amount = float(m.group(1)) * (10000 if m.group(2) else 1)
        if per_capita and people:
            amount *= people
        result["BUDGET"] = ExtractedSlot("BUDGET", str(int(amount)), "NUMBER", 0.95)
    else:
        # 没有「预算」字样时只认 3-6 位数字 + 元/块等量词，降低把年份、门牌号误判成预算的概率
        m = re.search(r"(\d{3,6})\s*(?:元|块|以内|左右)", text)
        if m:
            result["BUDGET"] = ExtractedSlot("BUDGET", m.group(1), "NUMBER", 0.75)

    for code, words in STYLE_KEYWORDS:
        if any(w in text for w in words):
            result["STYLE"] = ExtractedSlot("STYLE", code, "TEXT", 0.9)
            break

    for mode, words in TRANSPORT_KEYWORDS:
        if any(w in text for w in words):
            result["TRANSPORT"] = ExtractedSlot("TRANSPORT", mode, "TEXT", 0.9)
            break

    # 禁忌可多项并存，用逗号拼成 LIST 存一个槽位，读取方按逗号拆分
    taboos = [name for name, words in TABOO_KEYWORDS if any(w in text for w in words)]
    if taboos:
        result["TABOO"] = ExtractedSlot("TABOO", ",".join(taboos), "LIST", 0.92)

    return result


def slot_label(key: str) -> str:
    """槽位键转中文展示名，用于追问文案与前端回显；未知键原样返回。"""
    return {
        "ORIGIN": "出发地",
        "DEST": "目的地",
        "NIGHTS": "天数",
        "PEOPLE": "出行人数",
        "BUDGET": "预算",
        "STYLE": "行程风格",
        "TRANSPORT": "出行方式",
        "TABOO": "禁忌与偏好",
    }.get(key, key)


def clarify_question(key: str) -> str:
    """按缺失槽位生成一句追问；只覆盖必需槽位，其他槽位用通用兜底文案。"""
    return {
        "ORIGIN": "请问你从哪个城市出发？",
        "DEST": "想去哪里玩？可以告诉我城市或省份，比如「云南」「大理 + 丽江」。",
        "NIGHTS": "计划玩几天？比如「5 天 4 晚」。",
    }.get(key, f"请补充{slot_label(key)}。")
