# 工具提供方实现：把数据库里的 POI/酒店/交通/天气/餐厅表读成纯字典，供网关与引擎使用。
# 输入是 ToolRequest，输出 list/dict；本层不做业务裁剪与排序决策（排序偏好仅做粗筛），
# 具体选哪家酒店、哪个班次由 itinerary/engine 决定，保证「取数」与「编排」职责分离。
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Hotel, Poi, Restaurant, TransportOption, Weather
from app.tools import amap_api, aviationstack_api, weather_api
from app.tools.base import ToolRequest

# 与 intent 侧的出行方式文案对齐：用户说的是中文偏好，数据表存的是枚举码
TRANSPORT_MODE_TYPE = {
    "飞机优先": "FLIGHT",
    "高铁优先": "HIGHSPEED",
    "火车优先": "TRAIN",
    "自驾": "CAR_RENTAL",
    "公交优先": "BUS",
}


def jsonable(value):
    """把 Decimal/日期时间转成可 JSON 序列化的原语；其他类型原样返回。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return value


def row_dict(row, fields: list[str]) -> dict:
    """按白名单字段把 ORM 行转字典；白名单而非 __dict__，避免把内部列或敏感列透出到行程 JSON。"""
    return {f: jsonable(getattr(row, f)) for f in fields}


POI_FIELDS = [
    "id", "poi_code", "name", "city", "address", "longitude", "latitude", "category",
    "ticket_price", "open_time_desc", "open_time_start", "open_time_end", "booking_required",
    "booking_channel", "booking_advance_days", "suggest_duration_min", "queue_minutes",
    "sunrise_time", "sunset_time", "rating", "data_source", "query_time",
]
HOTEL_FIELDS = [
    "id", "hotel_code", "name", "city", "address", "longitude", "latitude", "hotel_type",
    "star", "score", "price_min", "price_max", "room_type", "available_rooms", "query_date",
    "data_source", "query_time",
]
OPTION_FIELDS = [
    "id", "option_code", "transport_type", "carrier", "trip_no", "dep_city", "arr_city",
    "dep_station", "arr_station", "dep_time", "arr_time", "duration_min", "price",
    "seat_left", "transfer_desc", "query_date", "data_source", "query_time",
]
WEATHER_FIELDS = [
    "id", "city", "forecast_date", "weather_text", "temp_min", "temp_max", "wind",
    "humidity", "precipitation", "dressing_tip", "data_source", "query_time",
]
RESTAURANT_FIELDS = [
    "id", "restaurant_code", "name", "city", "address", "longitude", "latitude", "category",
    "avg_price", "score", "signature_dish", "open_time_desc", "local_must_flag",
    "data_source", "query_time",
]


def query_pois(db: Session, req: ToolRequest) -> list[dict]:
    """按目的地城市取全部景点；不按日期过滤，开放时间由引擎排期时校验。

    某城市库中零结果时回源高德补齐（未配置 key 或调用失败则维持空结果并降级）。
    """
    cities = list(dict.fromkeys(req.dest_cities))
    rows = _query_pois(db, cities)
    missing = [city for city in cities if not any(r.city == city for r in rows)]
    if missing:
        for city in missing:
            amap_api.fill_pois(db, city)
        rows = _query_pois(db, cities)
    return [row_dict(r, POI_FIELDS) for r in rows]


def _query_pois(db: Session, cities: list[str]) -> list[Poi]:
    return db.scalars(
        select(Poi).where(Poi.city.in_(cities), Poi.deleted == 0)
    ).all()


def query_hotels(db: Session, req: ToolRequest) -> list[dict]:
    """按目的地城市取酒店；房态是查询时点的快照，引擎只在 available_rooms>0 时优先选用。

    某城市库中零结果时回源高德补齐。
    """
    cities = list(dict.fromkeys(req.dest_cities))
    rows = _query_hotels(db, cities)
    missing = [city for city in cities if not any(r.city == city for r in rows)]
    if missing:
        for city in missing:
            amap_api.fill_hotels(db, city)
        rows = _query_hotels(db, cities)
    return [row_dict(r, HOTEL_FIELDS) for r in rows]


def _query_hotels(db: Session, cities: list[str]) -> list[Hotel]:
    return db.scalars(
        select(Hotel).where(Hotel.city.in_(cities), Hotel.deleted == 0)
    ).all()


def query_transport(db: Session, req: ToolRequest) -> dict:
    """按「出发地 → 各目的地 → 出发地」生成往返各段交通选项。

    段号 leg_index 基于路线下标生成，与 engine._build_transport 的路线构造必须保持一致；
    每段只保留 4 个选项，且偏好方式排在前、同方式内按价格升序，减少下游选择成本。
    """
    legs: list[dict] = []
    route = [req.origin, *req.dest_cities, req.origin]
    preferred = TRANSPORT_MODE_TYPE.get(req.transport_mode or "", "")
    start = req.start_date or date.today()
    end = start + timedelta(days=max(req.day_count, 1) - 1)
    for i in range(len(route) - 1):
        dep, arr = route[i], route[i + 1]
        if dep == arr:
            # 同城段直接跳过：既避免生成「大理 → 大理」的假行程，也保证与引擎跳过逻辑对称
            continue
        stmt = select(TransportOption).where(
            TransportOption.dep_city == dep,
            TransportOption.arr_city == arr,
            TransportOption.deleted == 0,
        )
        rows = db.scalars(stmt).all()
        if not rows and preferred in ("", "FLIGHT"):
            # 只有未指定或明确飞机优先时才回源航班；火车/自驾/公交只读预置班次，避免拿航班硬凑
            dep_date = end if arr == req.origin else start
            aviationstack_api.fill_flights(db, dep, arr, dep_date, req.people)
            rows = db.scalars(stmt).all()
        options = [row_dict(r, OPTION_FIELDS) for r in rows]
        # 航班票价一律按航程估区间：历史记录 price 为空时补中值，避免交通成本被算成 0
        for option in options:
            if option.get("transport_type") != "FLIGHT":
                continue
            low, high = aviationstack_api.price_range(option.get("duration_min"))
            option["price_min"], option["price_max"] = low, high
            if not option.get("price"):
                option["price"] = round((low + high) / 2, 2)
            # 早期缓存没有区间说明（票价留空时期写入），读取时补齐，老数据也能显示范围
            desc = option.get("transfer_desc") or ""
            if "估算" not in desc:
                option["transfer_desc"] = f"{desc} · 票价约 {low:.0f}–{high:.0f} 元/人（估算）" if desc else (
                    f"票价约 {low:.0f}–{high:.0f} 元/人（估算）"
                )
            option["degrade_flag"] = 1
        options.sort(key=lambda o: (o["transport_type"] != preferred if preferred else False,
                                    o["price"] or 0))
        legs.append({"leg_index": i + 1, "from": dep, "to": arr, "options": options[:4]})
    return {"legs": legs}


def query_weather(db: Session, req: ToolRequest) -> dict:
    """按城市取行程日期区间内的逐日预报；区间为 [start_date, start_date+day_count-1]。

    库里缺哪天就向真实天气源补齐哪天（见 tools/weather_api.py），补齐失败仍按空结果降级；
    没有 start_date 时以今天为起点，因此「未来行程」在无日期时可能查不到预报，属于预期降级。
    """
    start = req.start_date or date.today()
    day_count = max(req.day_count, 1)
    end = start + timedelta(days=day_count - 1)
    expected = [start + timedelta(days=i) for i in range(day_count)]
    by_city: dict[str, list[dict]] = {}
    for city in req.dest_cities:
        rows = _city_weather(db, city, start, end)
        missing = [day for day in expected if day not in {r.forecast_date for r in rows}]
        if missing:
            weather_api.fill_missing(db, city, missing)
            rows = _city_weather(db, city, start, end)
        by_city[city] = [row_dict(r, WEATHER_FIELDS) for r in rows]
    return {"by_city": by_city}


def _city_weather(db: Session, city: str, start: date, end: date) -> list[Weather]:
    """查询某城市在日期区间内的天气行，供补齐前后复用。"""
    return db.scalars(
        select(Weather).where(
            Weather.city == city,
            Weather.forecast_date >= start,
            Weather.forecast_date <= end,
            Weather.deleted == 0,
        )
    ).all()


def query_food(db: Session, req: ToolRequest) -> list[dict]:
    """按目的地城市取餐厅；local_must_flag 供引擎在「想吃当地特色」时加权。

    某城市库中零结果时回源高德补齐。
    """
    cities = list(dict.fromkeys(req.dest_cities))
    rows = _query_food(db, cities)
    missing = [city for city in cities if not any(r.city == city for r in rows)]
    if missing:
        for city in missing:
            amap_api.fill_restaurants(db, city)
        rows = _query_food(db, cities)
    return [row_dict(r, RESTAURANT_FIELDS) for r in rows]


def _query_food(db: Session, cities: list[str]) -> list[Restaurant]:
    return db.scalars(
        select(Restaurant).where(Restaurant.city.in_(cities), Restaurant.deleted == 0)
    ).all()
