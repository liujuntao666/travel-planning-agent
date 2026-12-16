"""真实天气数据源（Open-Meteo）：只补齐库里缺失的日期，失败交给工具层降级。

为什么先查库：同一城市同一天会被多次规划复用，落库后不必重复请求外部接口；
为什么按日期补齐：天气工具按「城市 + 日期」精确匹配，缺哪天补哪天，不整段覆盖已有数据；
为什么静默失败：外部服务不可用属于预期故障，返回 0 条由 gateway 标降级为「天气待确认」。
"""
from datetime import date, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.logging import get_logger
from app.models import Hotel, Poi, Weather

log = get_logger(__name__)

# WMO 4677 天气码 → 中文描述（Open-Meteo 使用该编码）
WMO_TEXT = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "毛毛雨",
    53: "小雨",
    55: "中雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨",
    81: "强阵雨",
    82: "暴雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷暴伴冰雹",
}

# 城市坐标缓存：一次进程内避免重复地理编码；None 表示查过但失败，避免反复试错
_COORD_CACHE: dict[str, tuple[float, float] | None] = {}


def weather_text(code: int | None) -> str:
    """天气码转中文；未知码不猜测，统一标注待确认。"""
    if code is None:
        return "待确认"
    return WMO_TEXT.get(int(code), "待确认")


def dressing_tip(temp_max: float | None) -> str:
    """按最高温给一句穿衣建议；缺温度时提示出行前复核。"""
    if temp_max is None:
        return "气温数据缺失，出行前请再核对"
    if temp_max >= 30:
        return "炎热，穿透气衣物并注意防晒补水"
    if temp_max >= 24:
        return "温暖，短袖加薄外套，海边风大可备防风衣"
    if temp_max >= 16:
        return "凉爽，建议长袖加薄外套"
    if temp_max >= 8:
        return "偏冷，建议毛衣加外套"
    return "寒冷，建议羽绒服并注意保暖"


def _at(values: list | None, index: int):
    """安全按下标取值：接口各字段长度理论上一致，缺失时返回 None 而不是抛错。"""
    if not values or index >= len(values):
        return None
    return values[index]


def _city_coords(db: Session, city: str) -> tuple[float, float] | None:
    """城市坐标：优先复用资源表里已有的经纬度，没有再做地理编码。"""
    if city in _COORD_CACHE:
        return _COORD_CACHE[city]
    coords: tuple[float, float] | None = None
    for model in (Poi, Hotel):
        row = db.execute(
            select(model.longitude, model.latitude).where(
                model.city == city,
                model.longitude.is_not(None),
                model.latitude.is_not(None),
                model.deleted == 0,
            ).limit(1)
        ).first()
        if row and row[0] is not None and row[1] is not None:
            # 资源表按 (longitude, latitude) 查询，外部接口按 (latitude, longitude) 传参，这里统一成后者
            coords = (float(row[1]), float(row[0]))
            break
    if coords is None:
        coords = _geocode(city)
    _COORD_CACHE[city] = coords
    return coords


def _geocode(city: str) -> tuple[float, float] | None:
    """地名转坐标；失败只告警，返回 None 让上层降级。"""
    try:
        resp = httpx.get(
            settings.weather_geocode_base,
            params={"name": city, "count": 1, "language": "zh", "format": "json"},
            timeout=settings.weather_api_timeout_s,
        )
        resp.raise_for_status()
        results = (resp.json() or {}).get("results") or []
        if not results:
            log.warning("weather_geocode_empty city=%s", city)
            return None
        return float(results[0]["latitude"]), float(results[0]["longitude"])
    except Exception as exc:  # noqa: BLE001 - 外部接口任何异常都只降级，不影响主流程
        log.warning("weather_geocode_failed city=%s err=%s", city, exc)
        return None


def fetch_forecast(db: Session, city: str, start: date, end: date) -> list[dict]:
    """拉取 [start, end] 的逐日预报；关闭开关或调用失败时返回空列表。"""
    if not settings.weather_api_enabled:
        return []
    coords = _city_coords(db, city)
    if coords is None:
        return []
    try:
        resp = httpx.get(
            settings.weather_api_base,
            params={
                "latitude": coords[0],
                "longitude": coords[1],
                "daily": (
                    "weather_code,temperature_2m_max,temperature_2m_min,"
                    "precipitation_sum,wind_speed_10m_max"
                ),
                "timezone": "Asia/Shanghai",
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
            timeout=settings.weather_api_timeout_s,
        )
        resp.raise_for_status()
        daily = (resp.json() or {}).get("daily") or {}
    except Exception as exc:  # noqa: BLE001 - 网络/超限/解析失败统一降级
        log.warning("weather_api_failed city=%s err=%s", city, exc)
        return []

    days = daily.get("time") or []
    codes = daily.get("weather_code") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    precs = daily.get("precipitation_sum") or []
    winds = daily.get("wind_speed_10m_max") or []
    rows: list[dict] = []
    for index, day in enumerate(days):
        temp_max = _at(highs, index)
        wind = _at(winds, index)
        rows.append({
            "forecast_date": date.fromisoformat(day),
            "weather_text": weather_text(_at(codes, index)),
            "temp_min": _at(lows, index),
            "temp_max": temp_max,
            "wind": f"最大风速 {round(float(wind))} km/h" if wind is not None else None,
            "precipitation": float(_at(precs, index) or 0),
            "dressing_tip": dressing_tip(temp_max),
        })
    return rows


def fill_missing(db: Session, city: str, missing_dates: list[date]) -> int:
    """回源补齐缺失日期并落库，返回写入条数；已有日期不重复写。"""
    if not missing_dates or not settings.weather_api_enabled:
        return 0
    try:
        fetched = fetch_forecast(db, city, min(missing_dates), max(missing_dates))
    except Exception as exc:  # noqa: BLE001 - fetch 内部已收敛，这里兜住未预期异常
        log.warning("weather_fetch_failed city=%s err=%s", city, exc)
        return 0
    wanted = set(missing_dates)
    existing = set(db.scalars(
        select(Weather.forecast_date).where(
            Weather.city == city,
            Weather.forecast_date.in_(sorted(wanted)),
        )
    ).all())
    created = 0
    now = datetime.now()
    for row in fetched:
        if row["forecast_date"] not in wanted or row["forecast_date"] in existing:
            continue
        db.add(Weather(
            city=city,
            forecast_date=row["forecast_date"],
            weather_text=row["weather_text"],
            temp_min=row["temp_min"],
            temp_max=row["temp_max"],
            wind=row["wind"],
            humidity=None,
            precipitation=row["precipitation"],
            dressing_tip=row["dressing_tip"],
            data_source="OPEN_METEO",
            query_time=now,
            degrade_flag=0,
        ))
        existing.add(row["forecast_date"])
        created += 1
    if created:
        db.commit()
        log.info("weather_api_cached city=%s days=%s source=OPEN_METEO", city, created)
    return created
