"""Aviationstack 航班数据源：交通段库中零结果时回源，落库为交通选项。

免费版只提供「当前实时航班」快照，不提供未来日期排班与票价：
因此把实时时刻映射到行程日期上，并在备注里明确「快照 + 出行日以航司为准」；
票价按航程给出估算区间，price 字段存区间中值供预算汇总，区间写进备注供前端展示，
并置 degrade_flag 提示待确认，避免往返机票被当成 0 元把总预算算虚；
未配置 key 或调用失败时维持原有降级。
"""
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.logging import get_logger
from app.models import TransportOption

log = get_logger(__name__)

# 常用城市 → 主要机场 IATA 码；Aviationstack 按机场查询，不能用城市码（如北京 BJS）
AIRPORT_IATA = {
    "北京": "PEK", "上海": "PVG", "广州": "CAN", "深圳": "SZX", "成都": "CTU",
    "重庆": "CKG", "西安": "XIY", "杭州": "HGH", "南京": "NKG", "武汉": "WUH",
    "长沙": "CSX", "青岛": "TAO", "厦门": "XMN", "昆明": "KMG", "大理": "DLU",
    "丽江": "LJG", "三亚": "SYX", "海口": "HAK", "哈尔滨": "HRB", "大连": "DLC",
    "沈阳": "SHE", "郑州": "CGO", "济南": "TNA", "福州": "FOC", "南宁": "NNG",
    "贵阳": "KWE", "桂林": "KWL", "兰州": "LHW", "乌鲁木齐": "URC", "拉萨": "LXA",
    "天津": "TSN", "合肥": "HFE", "南昌": "KHN", "宁波": "NGB", "温州": "WNZ",
    "珠海": "ZUH", "无锡": "WUX", "烟台": "YNT", "张家界": "DYG", "西双版纳": "JHG",
}

# 航班时刻为机场当地时间，无需再做时区换算
_SNAPSHOT_NOTE = "直达 · 时刻为实时查询快照，出行日以航司为准"

# 国内经济舱单价经验区间（元/小时），短途设起步价、超长航线设上限，避免按航程线性放大失真
_FLIGHT_PRICE_PER_HOUR = (420, 720)
_FLIGHT_PRICE_FLOOR = 320
_FLIGHT_PRICE_CEILING = 2600


def price_range(duration_min: int | None) -> tuple[float, float]:
    """按航程估算单人票价区间；不足 1 小时按 1 小时算，避免短途算出离谱低价。"""
    hours = max(int(duration_min or 0), 60) / 60
    low = min(max(int(hours * _FLIGHT_PRICE_PER_HOUR[0] / 10) * 10, _FLIGHT_PRICE_FLOOR),
              _FLIGHT_PRICE_CEILING)
    high = min(max(int(hours * _FLIGHT_PRICE_PER_HOUR[1] / 10) * 10, low + 160),
               _FLIGHT_PRICE_CEILING + 600)
    return float(low), float(high)


def _enabled() -> bool:
    return bool(settings.aviationstack_api_key)


def _get(path: str, params: dict) -> dict:
    resp = httpx.get(
        f"{settings.aviationstack_base_url}{path}",
        params={"access_key": settings.aviationstack_api_key, **params},
        timeout=settings.aviationstack_timeout_s,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("error"):
        error = payload["error"]
        raise RuntimeError(f"aviationstack {error.get('code')}: {error.get('message')}")
    return payload


def _local(value: str | None) -> datetime | None:
    """取机场当地时间；Aviationstack 返回的就是当地时间，偏移标记不可靠，按字面时分使用。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=None)


def _flight_no(flight: dict) -> str:
    """航司码 + 航班号；接口的 iata 可能是完整班号（CA4183），避免重复拼接。"""
    iata = (flight.get("iata") or "").strip()
    number = str(flight.get("number") or "").strip()
    if iata and any(ch.isdigit() for ch in iata):
        return iata
    if iata and number:
        return number if number.upper().startswith(iata.upper()) else f"{iata}{number}"
    return number or iata


def fill_flights(
    db: Session,
    dep_city: str,
    arr_city: str,
    dep_date: date,
    people: int = 1,
    limit: int = 6,
) -> int:
    """补齐某一段航班并落库，返回写入条数；任何失败都返回 0。"""
    if not _enabled():
        return 0
    dep_iata = AIRPORT_IATA.get(dep_city)
    arr_iata = AIRPORT_IATA.get(arr_city)
    if not dep_iata or not arr_iata:
        return 0
    try:
        payload = _get("/flights", {
            "dep_iata": dep_iata,
            "arr_iata": arr_iata,
            "limit": limit,
        })
    except Exception as exc:  # noqa: BLE001 - 外部接口失败只降级
        log.warning("aviationstack_flights_failed %s->%s err=%s", dep_city, arr_city, exc)
        return 0

    now = datetime.now()
    created = 0
    for item in (payload.get("data") or [])[:limit]:
        if (item.get("flight_status") or "").lower() == "cancelled":
            continue
        departure = item.get("departure") or {}
        arrival = item.get("arrival") or {}
        dep_local = _local(departure.get("scheduled"))
        arr_local = _local(arrival.get("scheduled"))
        if dep_local is None or arr_local is None:
            continue
        # 把实时时刻平移到行程日期，跨天航班保留天数差
        dep_time = datetime.combine(dep_date, dep_local.time())
        arr_time = datetime.combine(dep_date + timedelta(days=(arr_local.date() - dep_local.date()).days),
                                    arr_local.time())
        flight_no = _flight_no(item.get("flight") or {})
        if not flight_no:
            continue
        code = f"AVSTACK-{flight_no}-{dep_time:%Y%m%d%H%M}"
        if db.scalar(select(TransportOption.id).where(TransportOption.option_code == code)):
            continue
        duration = max(int((arr_time - dep_time).total_seconds() // 60), 0)
        low, high = price_range(duration)
        db.add(TransportOption(
            option_code=code,
            transport_type="FLIGHT",
            carrier=(item.get("airline") or {}).get("name") or "未知航司",
            trip_no=flight_no,
            dep_city=dep_city,
            arr_city=arr_city,
            dep_station=departure.get("iata") or dep_iata,
            arr_station=arrival.get("iata") or arr_iata,
            dep_time=dep_time,
            arr_time=arr_time,
            duration_min=duration,
            # 免费版不返回票价：按航程估算区间，price 存中值供预算汇总，区间写进备注
            price=round((low + high) / 2, 2),
            seat_left=None,
            transfer_desc=f"{_SNAPSHOT_NOTE} · 票价约 {low:.0f}–{high:.0f} 元/人（估算）",
            query_date=dep_date,
            data_source="AVIATIONSTACK",
            query_time=now,
            degrade_flag=1,
        ))
        created += 1
    if created:
        db.commit()
        log.info("aviationstack_flights_cached %s->%s count=%s", dep_city, arr_city, created)
    return created
