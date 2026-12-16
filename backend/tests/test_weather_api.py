"""真实天气接入：编码映射、降级开关、缺失日期回源与落库。"""
from datetime import date

from sqlalchemy import select

from app.common.config import settings
from app.common.db import SessionLocal
from app.models import Weather
from app.tools import weather_api
from app.tools.base import ToolRequest
from app.tools.providers import query_weather


def test_weather_text_mapping():
    assert weather_api.weather_text(0) == "晴"
    assert weather_api.weather_text(61) == "小雨"
    assert weather_api.weather_text(95) == "雷阵雨"
    # 未知编码与空值都不猜测，统一标待确认
    assert weather_api.weather_text(999) == "待确认"
    assert weather_api.weather_text(None) == "待确认"


def test_dressing_tip_by_temperature():
    assert "防晒" in weather_api.dressing_tip(33)
    assert "温暖" in weather_api.dressing_tip(26)
    assert "羽绒服" in weather_api.dressing_tip(0)
    assert "再核对" in weather_api.dressing_tip(None)


def test_fill_missing_respects_switch(monkeypatch):
    monkeypatch.setattr(settings, "weather_api_enabled", False)
    assert weather_api.fill_missing(None, "三亚", [date(2030, 1, 1)]) == 0


def test_query_weather_fills_missing_day_from_api(client, monkeypatch):
    start = date(2030, 1, 1)

    def fake_fetch(db, city, begin, end):
        assert city == "三亚"
        assert begin == start
        return [{
            "forecast_date": start,
            "weather_text": "晴",
            "temp_min": 20.0,
            "temp_max": 27.0,
            "wind": "最大风速 12 km/h",
            "precipitation": 0.0,
            "dressing_tip": "温暖",
        }]

    monkeypatch.setattr(settings, "weather_api_enabled", True)
    monkeypatch.setattr(weather_api, "fetch_forecast", fake_fetch)

    db = SessionLocal()
    try:
        data = query_weather(
            db,
            ToolRequest(origin="成都", dest_cities=["三亚"], day_count=1, people=2, start_date=start),
        )
        rows = data["by_city"]["三亚"]
        assert len(rows) == 1
        assert rows[0]["data_source"] == "OPEN_METEO"
        assert rows[0]["weather_text"] == "晴"
        saved = db.scalar(
            select(Weather).where(Weather.city == "三亚", Weather.forecast_date == start)
        )
        assert saved is not None and saved.data_source == "OPEN_METEO"
    finally:
        db.close()


def test_fill_missing_swallows_api_failure(client, monkeypatch):
    monkeypatch.setattr(settings, "weather_api_enabled", True)

    def boom(db, city, begin, end):
        raise RuntimeError("network down")

    monkeypatch.setattr(weather_api, "fetch_forecast", boom)
    target = date(2031, 5, 1)
    db = SessionLocal()
    try:
        assert weather_api.fill_missing(db, "三亚", [target]) == 0
        assert db.scalar(
            select(Weather).where(Weather.city == "三亚", Weather.forecast_date == target)
        ) is None
    finally:
        db.close()
