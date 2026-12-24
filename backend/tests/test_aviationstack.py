"""Aviationstack 航班数据源：开关、时刻平移、去重与降级。"""
from datetime import date

from sqlalchemy import select

from app.common.config import settings
from app.common.db import SessionLocal
from app.models import TransportOption
from app.tools import aviationstack_api
from app.tools.base import ToolRequest
from app.tools.providers import query_transport


def _payload() -> dict:
    return {"data": [{
        "flight_status": "scheduled",
        "airline": {"name": "中国国际航空"},
        "flight": {"iata": "CA4115", "number": "4115"},
        "departure": {"iata": "CTU", "scheduled": "2030-01-01T08:00:00+00:00"},
        "arrival": {"iata": "PEK", "scheduled": "2030-01-01T10:35:00+00:00"},
    }]}


def test_aviationstack_disabled_without_key(client):
    db = SessionLocal()
    try:
        assert aviationstack_api.fill_flights(db, "成都", "北京", date(2030, 1, 1)) == 0
    finally:
        db.close()


def test_fill_flights_maps_snapshot_to_trip_date(client, monkeypatch):
    monkeypatch.setattr(settings, "aviationstack_api_key", "test-key")
    monkeypatch.setattr(aviationstack_api, "_get", lambda path, params: _payload())
    db = SessionLocal()
    try:
        assert aviationstack_api.fill_flights(db, "成都", "北京", date(2030, 1, 1), 2) == 1
        row = db.scalar(
            select(TransportOption).where(TransportOption.option_code == "AVSTACK-CA4115-203001010800")
        )
        assert row is not None
        # 接口返回的是机场当地时间，按字面时分平移到出行日
        assert row.dep_time.hour == 8 and row.arr_time.hour == 10
        assert row.duration_min == 155
        # 免费版不返票价，改为按航程估算区间：价格字段存中值，备注里带区间
        low, high = aviationstack_api.price_range(155)
        assert float(row.price) == round((low + high) / 2, 2)
        assert row.degrade_flag == 1
        assert "估算" in row.transfer_desc
        assert row.data_source == "AVIATIONSTACK"
        assert "快照" in row.transfer_desc
        # 同一航班重复回源不重复入库
        assert aviationstack_api.fill_flights(db, "成都", "北京", date(2030, 1, 1), 2) == 0
    finally:
        db.close()


def test_train_preference_skips_flight_source(client, monkeypatch):
    """高铁优先时火车段只读预置数据，不拿航班接口硬凑。"""
    called = []
    monkeypatch.setattr(
        aviationstack_api, "fill_flights", lambda *args, **kwargs: called.append(args) or 0
    )
    db = SessionLocal()
    try:
        query_transport(
            db,
            ToolRequest(
                origin="成都", dest_cities=["上海"], day_count=2, people=1, transport_mode="高铁优先"
            ),
        )
        assert called == []
    finally:
        db.close()


def test_flight_preference_fills_both_legs(client, monkeypatch):
    called = []
    monkeypatch.setattr(
        aviationstack_api, "fill_flights", lambda *args, **kwargs: called.append(args) or 0
    )
    db = SessionLocal()
    try:
        query_transport(
            db,
            ToolRequest(
                origin="成都", dest_cities=["上海"], day_count=2, people=1, transport_mode="飞机优先"
            ),
        )
        # 去程 + 返程各一次
        assert len(called) == 2
    finally:
        db.close()
