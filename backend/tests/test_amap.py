"""高德数据源：零结果回源、字段映射与去重。"""
from datetime import date

from sqlalchemy import select

from app.common.config import settings
from app.common.db import SessionLocal
from app.models import Hotel, Poi, Restaurant
from app.tools import amap_api
from app.tools.base import ToolRequest
from app.tools.providers import query_food, query_hotels, query_pois


def _fake_get(path: str, params: dict) -> dict:
    if path == "/geocode/geo":
        return {"status": "1", "geocodes": [{"adcode": "110000", "location": "116.407,39.904"}]}
    if params.get("types") == amap_api.POI_TYPES:
        return {"status": "1", "pois": [{
            "id": "B00001",
            "name": "故宫博物院",
            "type": "风景名胜;博物馆;博物馆",
            "location": "116.397,39.918",
            "address": "景山前街4号",
            "biz_ext": {"rating": "4.8", "cost": ""},
        }]}
    if params.get("types") == amap_api.HOTEL_TYPES:
        return {"status": "1", "pois": [{
            "id": "B00002",
            "name": "北京饭店",
            "type": "住宿服务;宾馆酒店",
            "location": "116.410,39.910",
            "address": "东长安街33号",
            "biz_ext": {"rating": "4.6", "cost": "800"},
        }]}
    return {"status": "1", "pois": [{
        "id": "B00003",
        "name": "全聚德烤鸭店",
        "type": "餐饮服务;中餐厅",
        "location": "116.400,39.900",
        "address": "前门大街30号",
        "biz_ext": {"rating": "4.5", "cost": "150"},
    }]}


def test_amap_disabled_without_key(client):
    db = SessionLocal()
    try:
        assert amap_api.fill_pois(db, "北京") == 0
    finally:
        db.close()


def test_amap_fill_maps_fields_and_dedupes(client, monkeypatch):
    monkeypatch.setattr(settings, "amap_api_key", "test-key")
    monkeypatch.setattr(amap_api, "_get", _fake_get)
    amap_api._CITY_CACHE.clear()
    db = SessionLocal()
    try:
        assert amap_api.fill_pois(db, "北京", limit=3) == 1
        poi = db.scalar(select(Poi).where(Poi.poi_code == "AMAP-B00001"))
        assert poi is not None and poi.city == "北京"
        assert poi.category == "博物馆" and poi.data_source == "AMAP"
        assert float(poi.rating) == 4.8
        # 门票缺失时不写 0，备注交给景区公示
        assert poi.ticket_price is None
        assert "公示" in poi.open_time_desc
        # 二次回源同一条不重复入库
        assert amap_api.fill_pois(db, "北京", limit=3) == 0
    finally:
        db.close()


def test_amap_fill_hotels_and_restaurants(client, monkeypatch):
    monkeypatch.setattr(settings, "amap_api_key", "test-key")
    monkeypatch.setattr(amap_api, "_get", _fake_get)
    amap_api._CITY_CACHE.clear()
    db = SessionLocal()
    try:
        assert amap_api.fill_hotels(db, "北京", limit=3) == 1
        hotel = db.scalar(select(Hotel).where(Hotel.hotel_code == "AMAP-HB00002"))
        assert hotel is not None and float(hotel.score) == 4.6
        assert float(hotel.price_min) == 800.0

        assert amap_api.fill_restaurants(db, "北京", limit=3) == 1
        food = db.scalar(select(Restaurant).where(Restaurant.restaurant_code == "AMAP-RB00003"))
        assert food is not None and float(food.avg_price) == 150.0
    finally:
        db.close()


def test_providers_fall_back_to_amap_when_city_missing(client, monkeypatch):
    monkeypatch.setattr(settings, "amap_api_key", "test-key")
    monkeypatch.setattr(amap_api, "_get", _fake_get)
    amap_api._CITY_CACHE.clear()
    req = ToolRequest(
        origin="成都", dest_cities=["北京"], day_count=2, people=2, start_date=date(2030, 1, 1)
    )
    db = SessionLocal()
    try:
        pois = query_pois(db, req)
        hotels = query_hotels(db, req)
        foods = query_food(db, req)
        assert any(p["name"] == "故宫博物院" and p["data_source"] == "AMAP" for p in pois)
        assert any(h["name"] == "北京饭店" for h in hotels)
        assert any(f["name"] == "全聚德烤鸭店" for f in foods)
    finally:
        db.close()
