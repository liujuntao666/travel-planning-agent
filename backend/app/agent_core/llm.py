# 大模型客户端：意图识别与槽位抽取的「增强路径」，位于规则抽取之后、行程生成之前。
# 输入是用户文本与最近若干轮历史，输出结构化的 intent/slots 字典；失败一律返回 None。
# 关键不变量：任何异常都必须吞掉并返回 None，让上层无感回退到确定性规则，绝不能让模型故障阻断主链路。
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


class LLMClient:
    """OpenAI 兼容协议客户端；未配置 LLM_API_KEY 时返回 None，走确定性规则引擎。

    超时由 llm_timeout_s 统一控制，且不做重试：主链路对时延敏感，宁可单次失败降级，也不叠加等待。
    """

    def __init__(self) -> None:
        self.enabled = bool(settings.llm_api_key.strip())
        # 即使未启用也照常构造，避免运行期属性缺失；真正拦截发生在 analyse/compose_reply 的 enabled 判断
        self._client = httpx.Client(
            base_url=settings.llm_base_url.rstrip("/"),
            timeout=settings.llm_timeout_s,
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
        )

    def analyse(self, text: str, history: list[str] | None = None) -> dict | None:
        """抽取意图与槽位，返回 dict；未启用、超时、非 JSON 或结构不符时一律返回 None。

        历史只截最近 6 条，既给模型多轮上下文，又控制 token 成本与延迟上限。
        """
        if not self.enabled:
            return None
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        # 历史原样按 user 角色回放，不区分角色：这里只借上下文消解指代，不追求严格对话结构
        for item in (history or [])[-6:]:
            messages.append({"role": "user", "content": item})
        messages.append({"role": "user", "content": text})
        try:
            resp = self._client.post(
                "/chat/completions",
                json={
                    "model": settings.llm_model,
                    "messages": messages,
                    "temperature": 0.1,  # 抽取任务要稳定，压低随机性
                    "response_format": {"type": "json_object"},  # 依赖服务端支持 JSON 模式，不支持会走异常分支
                },
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            data = json.loads(content)
            # 只接受 dict：模型偶尔会返回列表或纯字符串，此时视为失败交由规则兜底
            return data if isinstance(data, dict) else None
        except Exception as exc:  # 外部模型不可用时静默回退
            log.warning("LLM analyse failed: %s", exc)
            return None

    def compose_reply(self, facts: str) -> str | None:
        """把行程事实润色成自然语言回复；未启用或失败时返回 None，由调用方使用模板文案。"""
        if not self.enabled:
            return None
        try:
            resp = self._client.post(
                "/chat/completions",
                json={
                    "model": settings.llm_model,
                    "messages": [
                        # 明确禁止编造价格与班次，防止润色环节污染工具返回的事实
                        {"role": "system", "content": "你是旅行规划助手，用简洁中文总结行程，不编造价格与班次。"},
                        {"role": "user", "content": facts},
                    ],
                    "temperature": 0.4,  # 润色允许一定表达自由度，但仍偏低
                },
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except Exception as exc:
            log.warning("LLM compose failed: %s", exc)
            return None


# 进程级单例：复用 httpx 连接池，避免每轮对话重复建连
llm_client = LLMClient()
