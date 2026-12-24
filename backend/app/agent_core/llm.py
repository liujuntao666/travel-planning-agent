# 大模型客户端：意图识别、槽位抽取、行程解读与实时聊天话术的统一出口。
# 输入是业务侧准备好的提示词与上下文，输出文本或结构化字典；未配置 key、超时或返回异常时一律返回 None。
# 关键不变量：任何异常都必须吞掉并返回 None，让上层无感回退到规则/模板，绝不能让模型故障阻断主链路。
import json

import httpx

from app.common.config import settings
from app.common.logging import get_logger

log = get_logger(__name__)

# 提示词同时约束了输出协议和枚举取值：字段名与 slots.py 的 SLOT_KEYS 对齐，
# 取值必须落在规则侧认识的枚举里，否则上层会当作未知槽位丢弃。
SYSTEM_PROMPT = """你是旅游规划智能体。只输出 JSON，不要输出多余文字。
字段：intent（NEW_PLAN/ADJUST/CONSULT）、slots（ORIGIN/DEST/NIGHTS/PEOPLE/BUDGET/STYLE/TRANSPORT/TABOO）。
NIGHTS 用「5天4晚」格式；STYLE 取 RELAX/COUPLE/FAMILY/KIDS/HIKE/PHOTO/FOOD/COMMON；
TRANSPORT 取 飞机优先/高铁优先/火车优先/自驾/公交优先。未提及的槽位不要输出。"""

# 实时聊天顾问：面向 C 端用户，答案要短、可执行、不编造实时数据，避免给平台带来履约风险
ADVISOR_PROMPT = """你是旅游平台的旅行顾问，正在和用户实时聊天。
要求：
1. 只使用「用户资料」和「最近对话」里出现的事实，不编造价格、班次、库存、政策；
2. 中文回答，控制在 120 字以内，先给结论，再给 1-2 条可执行建议；
3. 信息不足时直接说明需要用户补充什么，一次最多问一个问题；
4. 不使用 Markdown 标题、列表符号与代码块。"""

# 行程解读：把引擎与工具产出的事实翻译成自然语言，数字必须原样引用
TRIP_PROMPT = """你是旅行规划助手，正在向用户汇报一份已经生成的行程。
要求：
1. 只能使用给定事实，价格、天数、预算、待确认项必须原样引用，不得改写或补充；
2. 中文输出，先一句话概括，再按天给要点，最后给 1 条下一步建议（编辑、导出或继续调整）；
3. 全文不超过 320 字；可以用「- Day 1」开头的行，但不要输出代码块。"""

# 调整指令解析：把自然语言收敛成受控字段，未提及的字段一律不输出，越界值由调用方夹取
ADJUSTMENT_PROMPT = """你是行程调整解析器。根据用户指令输出 JSON，不要输出多余文字。
字段（未提及就不要输出）：
add_days：整数，增加的天数；
remove_days：整数，减少的天数；
add_cities：字符串数组，新增目的地城市；
drop_cities：字符串数组，去掉的目的地城市；
near_scenic：布尔，住宿是否要靠近景区；
local_food：布尔，餐饮是否要本地特色；
add_taboos：字符串数组，新增禁忌（如 不吃辣、清真、素食、恐高、不购物）；
style_code：RELAX/COUPLE/FAMILY/KIDS/HIKE/PHOTO/FOOD/COMMON；
transport_mode：飞机优先/高铁优先/火车优先/自驾/公交优先；
budget_total：数字，用户明确给出的总预算（元）；
people：整数，出行人数。
只解析用户明确表达的调整，不要推测，不要改写出发地。"""


class LLMClient:
    """OpenAI 兼容协议客户端；未配置 LLM_API_KEY 时所有方法返回 None，走确定性规则引擎。

    超时由 llm_timeout_s 统一控制，实时聊天另有更短的 ai_chat_timeout_s；
    不做重试：主链路对时延敏感，宁可单次失败降级，也不叠加等待。
    """

    def __init__(self) -> None:
        self.enabled = bool(settings.llm_api_key.strip())
        # 即使未启用也照常构造，避免运行期属性缺失；真正拦截发生在 _complete 的 enabled 判断
        self._client = httpx.Client(
            base_url=settings.llm_base_url.rstrip("/"),
            timeout=settings.llm_timeout_s,
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
        )

    def _complete(self, messages: list[dict], scene: str, temperature: float,
                  max_tokens: int | None = None, timeout: float | None = None,
                  json_mode: bool = False) -> str | None:
        """统一的补全调用：负责超时、JSON 模式与异常收敛，失败只记日志并返回 None。

        timeout 显式传给单次请求，让聊天场景可以使用比后台任务更短的等待时间。
        """
        if not self.enabled:
            return None
        payload: dict = {
            "model": settings.llm_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or settings.llm_max_tokens,
        }
        if json_mode:
            # 依赖服务端支持 JSON 模式，不支持时会走异常分支并由上层回退
            payload["response_format"] = {"type": "json_object"}
        try:
            resp = self._client.post(
                "/chat/completions",
                json=payload,
                timeout=timeout or settings.llm_timeout_s,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                return None
            return content.strip() or None
        except Exception as exc:  # 外部模型不可用时静默回退
            log.warning("LLM %s failed: %s", scene, exc)
            return None

    def analyse(self, text: str, history: list[str] | None = None) -> dict | None:
        """抽取意图与槽位，返回 dict；未启用、超时、非 JSON 或结构不符时一律返回 None。

        历史只截最近 6 条，既给模型多轮上下文，又控制 token 成本与延迟上限。
        """
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        # 历史原样按 user 角色回放，不区分角色：这里只借上下文消解指代，不追求严格对话结构
        for item in (history or [])[-6:]:
            messages.append({"role": "user", "content": item})
        messages.append({"role": "user", "content": text})
        content = self._complete(messages, "analyse", temperature=0.1, json_mode=True)
        if not content:
            return None
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            log.warning("LLM analyse returned non-JSON content")
            return None
        # 只接受 dict：模型偶尔会返回列表或纯字符串，此时视为失败交由规则兜底
        return data if isinstance(data, dict) else None

    def compose_reply(self, facts: str) -> str | None:
        """把行程事实润色成自然语言回复；未启用或失败时返回 None，由调用方使用模板文案。"""
        return self._complete(
            [
                {"role": "system", "content": TRIP_PROMPT},
                {"role": "user", "content": facts},
            ],
            "compose_reply",
            temperature=0.4,
            max_tokens=600,
        )

    def advisor_reply(self, question: str, history: list[dict] | None = None,
                      context: str = "") -> str | None:
        """实时聊天顾问回复：历史保留角色，用户资料拼进 system，限长避免刷屏。

        history 只保留最近 8 条且丢弃空内容，避免把失败消息或占位符带进提示词。
        """
        messages = [{
            "role": "system",
            "content": f"{ADVISOR_PROMPT}\n\n用户资料：\n{context or '暂无'}",
        }]
        for item in (history or [])[-8:]:
            content = (item.get("content") or "").strip()
            if not content:
                continue
            role = "assistant" if str(item.get("role", "")).upper() in ("ADVISOR", "ASSISTANT") else "user"
            messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": question})
        return self._complete(
            messages,
            "advisor_reply",
            temperature=0.6,
            max_tokens=300,
            timeout=settings.ai_chat_timeout_s,
        )

    def analyse_adjustment(self, text: str, brief: str) -> dict | None:
        """把「加一天」「住得离景区近」这类调整指令解析成受控字段；失败返回 None。

        brief 是当前行程摘要，用于消解「再近一点」这类省略表达；
        模型只负责理解，字段合法性、取值夹取仍由 dialog 侧完成。
        """
        content = self._complete(
            [
                {"role": "system", "content": ADJUSTMENT_PROMPT},
                {"role": "user", "content": f"当前行程：{brief}\n用户指令：{text}"},
            ],
            "analyse_adjustment",
            temperature=0.1,
            json_mode=True,
        )
        if not content:
            return None
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            log.warning("LLM analyse_adjustment returned non-JSON content")
            return None
        return data if isinstance(data, dict) else None


# 进程级单例：复用 httpx 连接池，避免每轮对话重复建连
llm_client = LLMClient()
