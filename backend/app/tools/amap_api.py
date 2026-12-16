"""高德开放平台数据源：景点 / 酒店 / 餐饮按城市回源并落库。

与天气一样遵循「先查库、缺则回源、失败降级」：providers 只在某城市零结果时调用这里，
写入后标记 data_source=AMAP；未配置 AMAP_API_KEY 时直接返回 0，不影响主流程。
"""
from datetime import datetime, time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.logging import get_logger
from app.models import Hotel, Poi, Restaurant

log = get_logger(__name__)

# 高德 POI 类型码：风景名胜、博物馆、住宿服务、餐饮服务
POI_TYPES = "110000|140000"
HOTEL_TYPES = "100000"
FOOD_TYPES = "050000"

# 地理编码结果缓存：同城多次回源只解析一次
_CITY_CACHE: dict[str, dict | None] = {}


def _enabled() -> bool:
    return bool(settings.amap_api_key)


def _get(path: str, params: dict) -> dict:
    """调用高德 Web 服务；任何失败都抛异常，由上层统一收敛为「不补数据」。"""
    query = {"key": settings.amap_api_key, **params}
    resp = httpx.get(f"{settings.amap_base_url}{path}", params=query, timeout=settings.amap_timeout_s)
    resp.raise_for_status()
    payload = resp.json()
    if str(payload.get("status")) != "1":
        raise RuntimeError(f"amap {payload.get('infocode')}: {payload.get('info')}")
    return payload


def _city_info(city: str) -> dict | None:
    """城市 → adcode 与中心坐标；失败缓存 None，避免同一次行程反复重试。"""
    if city in _CITY_CACHE:
        return _CITY_CACHE[city]
    info: dict | None = None
    try:
        payload = _get("/geocode/geo", {"address": city, "city": city})
        geocodes = payload.get("geocodes") or []
        if geocodes:
            location = geocodes[0].get("location") or ""
            lon, _, lat = location.partition(",")
            info = {
                "adcode": geocodes[0].get("adcode") or city,
                "longitude": float(lon) if lon else None,
                "latitude": float(lat) if lat else None,
            }
    except Exception as exc:  # noqa: BLE001 - 外部接口失败只降级
        log.warning("amap_geocode_failed city=%s err=%s", city, exc)
    _CITY_CACHE[city] = info
    return info


def _coord(poi: dict) -> tuple[float | None, float | None]:
    location = poi.get("location") or ""
    lon, _, lat = location.partition(",")
    try:
        return float(lon), float(lat)
    except ValueError:
        return None, None


def _biz(poi: dict, key: str) -> float | None:
    biz_ext = poi.get("biz_ext") or {}
    value = biz_ext.get(key)
    if value in (None, "", [], {}):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _category(poi: dict) -> str:
    """高德类型串映射到行程风格权重使用的类目。"""
    text = poi.get("type") or ""
    if "博物馆" in text or "展览" in text:
        return "博物馆"
    if "动物园" in text or "水族馆" in text or "植物园" in text:
        return "动植物园"
    if "游乐" in text or "主题公园" in text:
        return "亲子乐园"
    if "商业街" in text or "步行街" in text:
        return "街区"
    return "景观"


def _text_search(city: str, keywords: str, types: str, limit: int) -> list[dict]:
    info = _city_info(city)
    if info is None:
        return []
    payload = _get("/place/text", {
        "keywords": keywords,
        "city": info["adcode"],
        "citylimit": "true",
        "types": types,
        "offset": str(limit),
        "page": "1",
        "extensions": "all",
    })
    return (payload.get("pois") or [])[:limit]


def fill_pois(db: Session, city: str, limit: int = 10) -> int:
    """城市无景点时按高德数据补齐，返回写入条数。"""
    if not _enabled():
        return 0
    try:
        pois = _text_search(city, "景点", POI_TYPES, limit)
    except Exception as exc:  # noqa: BLE001
        log.warning("amap_poi_failed city=%s err=%s", city, exc)
        return 0
    now = datetime.now()
    created = 0
    for poi in pois:
        code = f"AMAP-{poi.get('id')}"
        if db.scalar(select(Poi.id).where(Poi.poi_code == code)):
            continue
        lon, lat = _coord(poi)
        if lon is None or lat is None:
            continue
        db.add(Poi(
            poi_code=code,
            name=poi.get("name") or "景点",
            city=city,
            address=poi.get("address") if isinstance(poi.get("address"), str) else None,
            longitude=lon,
            latitude=lat,
            category=_category(poi),
            # 门票价格高德不保证，缺失就留空，由前端提示现场确认，不做估算
            ticket_price=None,
            open_time_desc="开放时间与门票以景区公示为准",
            open_time_start=time(9),
            open_time_end=time(18),
            booking_required=0,
            suggest_duration_min=120,
            queue_minutes=0,
            rating=_biz(poi, "rating"),
            data_source="AMAP",
            query_time=now,
            degrade_flag=0,
        ))
        created += 1
    if created:
        db.commit()
        log.info("amap_pois_cached city=%s count=%s", city, created)
    return created


def fill_hotels(db: Session, city: str, limit: int = 6) -> int:
    """城市无酒店时按高德住宿数据补齐，返回写入条数。"""
    if not _enabled():
        return 0
    try:
        pois = _text_search(city, "酒店", HOTEL_TYPES, limit)
    except Exception as exc:  # noqa: BLE001
        log.warning("amap_hotel_failed city=%s err=%s", city, exc)
        return 0
    now = datetime.now()
    created = 0
    for poi in pois:
        code = f"AMAP-H{poi.get('id')}"
        if db.scalar(select(Hotel.id).where(Hotel.hotel_code == code)):
            continue
        lon, lat = _coord(poi)
        if lon is None or lat is None:
            continue
        cost = _biz(poi, "cost")
        db.add(Hotel(
            hotel_code=code,
            name=poi.get("name") or "酒店",
            city=city,
            address=poi.get("address") if isinstance(poi.get("address"), str) else None,
            longitude=lon,
            latitude=lat,
            hotel_type="HOTEL",
            star=None,
            score=_biz(poi, "rating"),
            price_min=cost,
            price_max=cost,
            room_type=None,
            available_rooms=6,
            query_date=datetime.now().date(),
            data_source="AMAP",
            query_time=now,
            degrade_flag=0,
        ))
        created += 1
    if created:
        db.commit()
        log.info("amap_hotels_cached city=%s count=%s", city, created)
    return created


def fill_restaurants(db: Session, city: str, limit: int = 6) -> int:
    """城市无餐厅时按高德餐饮数据补齐，返回写入条数。"""
    if not _enabled():
        return 0
    try:
        pois = _text_search(city, "餐厅", FOOD_TYPES, limit)
    except Exception as exc:  # noqa: BLE001
        log.warning("amap_food_failed city=%s err=%s", city, exc)
        return 0
    now = datetime.now()
    created = 0
    for poi in pois:
        code = f"AMAP-R{poi.get('id')}"
        if db.scalar(select(Restaurant.id).where(Restaurant.restaurant_code == code)):
            continue
        lon, lat = _coord(poi)
        if lon is None or lat is None:
            continue
        db.add(Restaurant(
            restaurant_code=code,
            name=poi.get("name") or "餐厅",
            city=city,
            address=poi.get("address") if isinstance(poi.get("address"), str) else None,
            longitude=lon,
            latitude=lat,
            category=_category(poi),
            avg_price=_biz(poi, "cost"),
            score=_biz(poi, "rating"),
            signature_dish=None,
            open_time_desc=None,
            local_must_flag=0,
            data_source="AMAP",
            query_time=now,
            degrade_flag=0,
        ))
        created += 1
    if created:
        db.commit()
        log.info("amap_restaurants_cached city=%s count=%s", city, created)
    return created
