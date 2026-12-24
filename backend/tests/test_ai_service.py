"""AI 服务层单测：验证「模型可用走模型、不可用回退模板」与调整字段的白名单约束。"""
import pytest

from app.agent_core import ai_service, dialog
from app.agent_core.llm import llm_client
from app.common.config import settings
from app.itinerary.engine import PlanInput


def _plan() -> dict:
    return {
        "trip": {"title": "大理丽江 5 日", "day_count": 5, "night_count": 4},
        "days": [
            {
                "day_index": 1,
                "city": "大理",
                "theme": "古城漫游",
                "items": [{"item_type": "POI", "ref_name": "大理古城"}],
            }
        ],
        "budget": {"total": 6800, "per_person": 3400, "budget_total": 8000, "over_budget": False},
        "degrade_notes": ["天气数据待确认"],
    }


def test_keyword_reply_covers_high_frequency_topics():
    assert "预算" in ai_service.keyword_reply("预算怎么分配？")
    assert ai_service.keyword_reply("随便聊聊") == ai_service.DEFAULT_REPLY


def test_advisor_reply_falls_back_when_model_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "ai_chat_enabled", True)
    monkeypatch.setattr(llm_client, "advisor_reply", lambda *args, **kwargs: None)
    reply, source = ai_service.advisor_reply("酒店怎么选", [], "暂无用户资料")
    assert source == "RULE"
    assert "住宿" in reply


def test_advisor_reply_uses_model_when_available(monkeypatch):
    monkeypatch.setattr(settings, "ai_chat_enabled", True)
    monkeypatch.setattr(llm_client, "advisor_reply", lambda *args, **kwargs: "AI 建议")
    reply, source = ai_service.advisor_reply("酒店怎么选", [], "暂无")
    assert (reply, source) == ("AI 建议", "LLM")


def test_advisor_reply_respects_switch(monkeypatch):
    monkeypatch.setattr(settings, "ai_chat_enabled", False)
    monkeypatch.setattr(
        llm_client, "advisor_reply", lambda *args, **kwargs: pytest.fail("开关关闭时不应调用模型")
    )
    reply, source = ai_service.advisor_reply("天气怎么样", [], "暂无")
    assert source == "RULE"
    assert "天气" in reply


def test_narrate_plan_falls_back_to_none(monkeypatch):
    monkeypatch.setattr(llm_client, "compose_reply", lambda facts: None)
    assert ai_service.narrate_plan(_plan(), {"ORIGIN": "杭州"}) is None


def test_narrate_plan_returns_model_text(monkeypatch):
    captured: dict[str, str] = {}

    def fake(facts: str) -> str:
        captured["facts"] = facts
        return "这是 AI 生成的行程解读"

    monkeypatch.setattr(llm_client, "compose_reply", fake)
    assert ai_service.narrate_plan(_plan(), {}) == "这是 AI 生成的行程解读"
    # 事实必须带进提示词，否则模型只能凭空编造
    assert "大理古城" in captured["facts"]
    assert "6800" in captured["facts"]


def test_apply_llm_adjustment_applies_whitelisted_fields():
    input_ = PlanInput(origin="杭州", dest_cities=["大理"], day_count=4, people=2)
    changes: list[str] = []
    applied = dialog._apply_llm_adjustment(
        input_,
        {
            "add_days": "2",
            "add_cities": ["丽江", "丽江"],
            "near_scenic": True,
            "add_taboos": ["不吃辣"],
            "style_code": "relax",
            "transport_mode": "高铁优先",
        },
        changes,
    )
    assert applied
    assert input_.day_count == 6
    assert input_.dest_cities == ["大理", "丽江"]
    assert input_.near_scenic and input_.transport_mode == "高铁优先"
    assert "不吃辣" in input_.taboos and input_.style_code == "RELAX"
    assert any("丽江" in item for item in changes)


def test_apply_llm_adjustment_clamps_days_and_ignores_invalid_fields():
    input_ = PlanInput(origin="杭州", dest_cities=["大理", "丽江"], day_count=14)
    changes: list[str] = []
    applied = dialog._apply_llm_adjustment(
        input_,
        {
            "add_days": 99,
            "drop_cities": ["大理", "丽江"],
            "style_code": "UNKNOWN",
            "transport_mode": "火箭",
            "budget_total": 100,
            "people": 99,
            "origin": "上海",
        },
        changes,
    )
    assert applied
    assert input_.day_count == settings.max_day_count
    # 目的地不能被删空，未知风格/交通方式一律忽略
    assert input_.dest_cities == ["大理", "丽江"]
    assert input_.style_code == "COMMON"
    # 预算与人数已开放调整，人数按上限夹取；出发地仍不在白名单
    assert input_.budget_total == 100
    assert input_.people == settings.max_people
    assert input_.origin == "杭州"


def test_analyse_adjustment_returns_none_when_disabled(monkeypatch):
    monkeypatch.setattr(llm_client, "enabled", False)
    assert llm_client.analyse_adjustment("帮我加一天", "杭州出发，4 天") is None
