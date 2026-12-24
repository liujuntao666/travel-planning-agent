# 行程引擎：把 PlanInput（用户需求）与 ToolBundle（工具取数）编排成可执行的逐日行程。
# 输出 plan 字典，包含 days/transports/budget/issues 等，是版本快照与导出的唯一事实来源。
# 关键不变量：编排全程「只排已知信息」，缺数据一律标 degrade 并写 degrade_notes，绝不用估算值冒充实时结果。
# 顺序依赖：必须先定交通时间窗，再排景点与正餐，最后算预算并校验，否则跨城日会排进赶不上车的点位。
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.itinerary.geo import (
    from_minutes,
    haversine_km,
    to_minutes,
    travel_minutes,
)
from app.itinerary.styles import StyleConfig
from app.itinerary.validator import validate_plan
from app.tools.base import ToolBundle

# 条目类型与交通方式的中文/枚举映射，保证 plan 内部统一用枚举，展示层再转中文
TOOL_LABELS = {"POI": "景点", "TRANSPORT": "交通", "HOTEL": "住宿", "WEATHER": "天气", "FOOD": "美食"}
MODE_TYPE = {"飞机优先": "FLIGHT", "高铁优先": "HIGHSPEED", "火车优先": "TRAIN", "自驾": "CAR_RENTAL", "公交优先": "BUS"}

# 每天的时间骨架（单位：分钟）：上午、下午、晚间三个活动窗，午餐与晚餐两个正餐窗
# 这些窗口是排期的硬边界，景点只会落在 [上午开始, 晚间结束] 之间，正餐只会在各自窗口内插入
MORNING = (9 * 60, 12 * 60)
AFTERNOON = (13 * 60 + 30, 18 * 60)
EVENING = (19 * 60 + 30, 21 * 60 + 30)
LUNCH = (12 * 60, 13 * 60 + 30)
DINNER = (18 * 60, 19 * 60 + 30)
MEAL_MINUTES = 90
# 需要午休的风格（亲子/家庭）在午餐后插入的固定休息时长
NAP_MINUTES = 60


@dataclass
class PlanInput:
    """引擎的唯一入参；字段与槽位/行程表一一对应，改这里需同步检查 dialog 的组装逻辑。"""
    origin: str
    dest_cities: list[str]
    day_count: int
    people: int = 2
    budget_total: float | None = None
    style_code: str = "COMMON"
    transport_mode: str | None = None
    taboos: list[str] = field(default_factory=list)
    start_date: date | None = None
    title: str | None = None
    near_scenic: bool = False
    local_food: bool = False


def _date_of(start: date, offset: int) -> str:
    """起始日加偏移量，返回 ISO 日期字符串；行程内所有日期都由它推导，保证前后一致。"""
    return (start + timedelta(days=offset)).isoformat()


def _allocate_days(cities: list[str], total: int) -> list[str]:
    """把总天数按城市均分，余数从前往后各加一天；城市缺失时返回「待确认」占位。

    返回的是长度恰为 total 的「每天属于哪个城市」序列，引擎按它逐日取 POI，因此必须严格对齐天数。
    """
    if not cities:
        return ["待确认"] * total
    base, rem = divmod(total, len(cities))
    seq: list[str] = []
    for i, city in enumerate(cities):
        seq.extend([city] * (base + (1 if i < rem else 0)))
    while len(seq) < total:
        # 城市数多于天数时 base 可能为 0，尾部用最后一个城市补齐，保证序列长度正确
        seq.append(cities[-1])
    return seq[:total]


def _pick_transport_option(options: list[dict], preferred: str) -> dict | None:
    """从某段的候选中选一个：优先命中用户偏好的交通方式，其次余票多，最后价格低。"""
    if not options:
        return None
    def key(option: dict):
        # 第一项是「不是偏好方式」的布尔值，False 排前面；余票取负数实现降序，价格升序
        return (
            option.get("transport_type") != preferred if preferred else False,
            -(option.get("seat_left") or 0),
            float(option.get("price") or 0),
        )
    return sorted(options, key=key)[0]


def _build_transport(input_: PlanInput, tools: ToolBundle, city_days: list[str]) -> tuple[list[dict], list[dict], dict[int, int]]:
    """返回 (交通腿, 交通条目, 每一天的到达/出发分钟)。

    第三项实际是 {天序号: {arrival_min, departure_min}}，用来给当天活动窗让位：
    到达日从落地后 1 小时才开始排景点，返程日要在发车前 2 小时结束活动。
    交通腿与城际换乘日一一绑定，日期映射规则见函数内注释，改动会影响跨城日的排期。
    """
    route = [input_.origin, *input_.dest_cities, input_.origin]
    preferred = MODE_TYPE.get(input_.transport_mode or "", "")
    transport_data = tools.data("TRANSPORT", {"legs": []})
    legs_raw = {leg["leg_index"]: leg for leg in transport_data.get("legs", [])}
    legs: list[dict] = []
    day_windows: dict[int, dict[str, int | None]] = {}

    # 每段交通对应的日期：首段=第 1 天；城际段=抵达新城市首日；返程=最后一天
    city_start_day: dict[str, int] = {}
    seen: set[str] = set()
    for idx, city in enumerate(city_days):
        if city not in seen:
            seen.add(city)
            city_start_day[city] = idx + 1

    for leg_index in range(1, len(route)):
        dep, arr = route[leg_index - 1], route[leg_index]
        if dep == arr:
            # 与 providers.query_transport 的跳过逻辑对称：同城不生成交通腿
            continue
        if leg_index == 1:
            target_day = 1
        elif leg_index == len(route) - 1:
            target_day = len(city_days)
        else:
            # 中间段落在「新城市第一天」，即换城当天
            target_day = city_start_day.get(arr, 1)
        target = (input_.start_date or date.today()) + timedelta(days=target_day - 1)
        options = (legs_raw.get(leg_index) or {}).get("options", [])
        chosen = _pick_transport_option(options, preferred)
        base = {
            "leg_index": leg_index,
            "from_city": dep,
            "to_city": arr,
            "transport_type": (chosen or {}).get("transport_type") or MODE_TYPE.get(input_.transport_mode or "", "HIGHSPEED"),
            "carrier": (chosen or {}).get("carrier"),
            "trip_no": (chosen or {}).get("trip_no"),
            "dep_station": (chosen or {}).get("dep_station"),
            "arr_station": (chosen or {}).get("arr_station"),
            "dep_time": None,
            "arr_time": None,
            "duration_min": (chosen or {}).get("duration_min"),
            "price": (chosen or {}).get("price"),
            # 航班只有估算区间，把上下限带到腿上路，供前端展示「约 X–Y 元/人」
            "price_min": (chosen or {}).get("price_min"),
            "price_max": (chosen or {}).get("price_max"),
            "transfer_desc": (chosen or {}).get("transfer_desc"),
            "option_id": (chosen or {}).get("id"),
            "data_source": (chosen or {}).get("data_source"),
            # 航班票价是估算值，选项上的降级标记要带到腿上，前端才会提示「待确认」
            "degrade_flag": (chosen or {}).get("degrade_flag") or 0,
        }
        if chosen and chosen.get("dep_time"):
            try:
                # 数据表只存时分，这里把它贴到行程日期上，重建完整的出发/到达时刻
                dep_dt = datetime.fromisoformat(str(chosen["dep_time"]))
                arr_dt = datetime.fromisoformat(str(chosen["arr_time"])) if chosen.get("arr_time") else None
                dep_full = datetime.combine(target, dep_dt.time())
                if arr_dt:
                    # 到达日期与出发日期不同视为跨夜，到达时刻顺延一天
                    offset = 0 if arr_dt.date() == dep_dt.date() else 1
                    arr_full = datetime.combine(target + timedelta(days=offset), arr_dt.time())
                else:
                    arr_full = dep_full + timedelta(minutes=int(chosen.get("duration_min") or 0))
                base["dep_time"] = dep_full.isoformat(sep=" ")
                base["arr_time"] = arr_full.isoformat(sep=" ")
                base["duration_min"] = int((arr_full - dep_full).total_seconds() // 60)
            except ValueError:
                # 时间格式异常时保留空时刻并降级，避免整段交通丢失
                base["degrade_flag"] = 1
        else:
            base["degrade_flag"] = 1
            base["carrier"] = "信息待确认"
            base["transfer_desc"] = "实时班次不可用，出行前请确认"
        legs.append(base)

        window = day_windows.setdefault(target_day, {"arrival_min": None, "departure_min": None})
        if base["arr_time"]:
            # 落地后预留 60 分钟出站/取行李，作为当天最早可开始活动时间
            window["arrival_min"] = max(window["arrival_min"] or 0, to_minutes(base["arr_time"][11:16]) + 60)
        if leg_index == len(route) - 1 and base["dep_time"]:
            # 返程日提前 120 分钟停止活动，留出前往车站/机场的时间
            window["departure_min"] = to_minutes(base["dep_time"][11:16]) - 120

        base["_target_day"] = target_day
    return legs, [], day_windows


def _filter_pois(pois: list[dict], taboos: list[str]) -> list[dict]:
    """按禁忌剔除景点：不购物剔除购物类，恐高剔除雪山/索道类；只做粗粒度名称与类目匹配。"""
    result = []
    for poi in pois:
        name = poi.get("name") or ""
        category = poi.get("category") or ""
        if "不购物" in taboos and ("购物" in name or "购物" in category):
            continue
        if "恐高" in taboos and ("雪山" in name or "索道" in name):
            continue
        result.append(poi)
    return result


def _pick_pois(candidates: list[dict], count: int, style: StyleConfig,
               start_lat: float | None, start_lon: float | None) -> list[dict]:
    """按风格权重与评分选出 count 个景点，再用最近邻贪心排序减少回头路。

    这是「先选点再排序」的两段式：选点看风格与评分，排序只看距离。
    最近邻是贪心近似，不保证全局最短路径，但实现简单、结果稳定，适合单日 2-4 个点的规模。
    """
    if count <= 0 or not candidates:
        return []
    ranked = sorted(
        candidates,
        key=lambda p: (-style.weight_for(p.get("category")), -(float(p.get("rating") or 0))),
    )
    picked = ranked[:count]
    # 最近邻排序，减少回头路
    ordered: list[dict] = []
    cur_lat, cur_lon = start_lat, start_lon
    while picked:
        nxt = min(
            picked,
            key=lambda p: haversine_km(cur_lat, cur_lon, p.get("latitude"), p.get("longitude")),
        )
        ordered.append(nxt)
        picked.remove(nxt)
        cur_lat, cur_lon = nxt.get("latitude"), nxt.get("longitude")
    return ordered


def _hotel_for(city: str, hotels: list[dict], near_scenic: bool,
               anchor: tuple[float | None, float | None], level: str) -> dict | None:
    """为某城市选一家酒店：先筛有房量的，再按「靠近景区 / 预算档次」的排序键取第一。

    无房量时不直接放弃，而是退回该城市全部酒店——数据源房态可能滞后，
    宁可给出候选并让用户确认，也好过整晚留空；返回 None 仅表示该城市根本没有酒店数据。
    """
    options = [h for h in hotels if h.get("city") == city and (h.get("available_rooms") or 0) > 0]
    if not options:
        options = [h for h in hotels if h.get("city") == city]
    if not options:
        return None

    def key(h: dict):
        dist = haversine_km(anchor[0], anchor[1], h.get("latitude"), h.get("longitude"))
        # 用户显式要求「住得离景区近」时，距离优先于一切；否则按预算档次切换评分/价格/距离的优先级
        if near_scenic:
            return (dist, float(h.get("price_min") or 0))
        if level == "经济":
            return (float(h.get("price_min") or 0), -float(h.get("score") or 0))
        if level == "高端":
            return (-float(h.get("score") or 0), -float(h.get("price_min") or 0))
        return (-float(h.get("score") or 0), dist)
    return sorted(options, key=key)[0]


def _restaurants_for(city: str, restaurants: list[dict], local_food: bool) -> list[dict]:
    """取某城市餐厅并按评分排序；用户想吃本地特色时，当地必吃标记优先于评分。"""
    options = [r for r in restaurants if r.get("city") == city]
    return sorted(
        options,
        key=lambda r: (
            -(r.get("local_must_flag") or 0) if local_food else 0,
            -(float(r.get("score") or 0)),
        ),
    )


def _period_of(minute: int) -> str:
    """按开始时间粗分时段；午餐窗口（12:00-13:30）会落在 AFTERNOON，时段仅用于展示分组。"""
    if minute < MORNING[1]:
        return "MORNING"
    if minute < DINNER[0]:
        return "AFTERNOON"
    return "EVENING"


def build_plan(input_: PlanInput, tools: ToolBundle, style: StyleConfig) -> dict:
    """编排完整行程，返回可直接落版本快照的 plan 字典。

    逐日流程固定：算当天城市与可用时间窗 → 选点并单时间轴排期 → 补正餐 → 插交通 → 兜底自由活动
    → 重排序号 → 配天气与住宿。日与日之间共享 used_pois 与 meal_cursor，保证不重复也不连续同餐厅。
    最终一定跑一次 validate_plan，并在清理内部字段前完成，ERROR 会让 valid_flag 为 False。
    """
    # 未给开始日期时默认 7 天后出发，给用户留出准备与预约时间
    start = input_.start_date or (date.today() + timedelta(days=7))
    city_days = _allocate_days(input_.dest_cities, input_.day_count)
    pois = tools.data("POI", [])
    hotels = tools.data("HOTEL", [])
    restaurants = tools.data("FOOD", [])
    weather_data = tools.data("WEATHER", {"by_city": {}}).get("by_city", {})
    legs, _, day_windows = _build_transport(input_, tools, city_days)

    # 跨天共享的排期状态：used_pois 防止同一景点重复出现，meal_cursor 让同城多日轮换餐厅
    used_pois: set[int] = set()
    meal_cursor: dict[str, int] = {}
    days: list[dict] = []
    lodging_rows: list[dict] = []
    degrade_notes: list[str] = []

    # 预算档次（用于住宿选择）：按人均预算粗分三档，只影响住宿排序偏好，不限制总花费
    per_person_budget = (input_.budget_total or 0) / max(input_.people, 1)
    budget_level = "经济" if 0 < per_person_budget <= 1500 else ("高端" if per_person_budget > 3000 else "舒适")

    for day_index in range(1, input_.day_count + 1):
        city = city_days[day_index - 1]
        day_date = _date_of(start, day_index - 1)
        window = day_windows.get(day_index, {})
        arrival_min = window.get("arrival_min")
        departure_min = window.get("departure_min")
        # 当天可用区间 = [上午最早, 晚间最晚] 与交通到达/出发约束的交集
        start_min = max(MORNING[0], arrival_min or 0)
        end_min = min(EVENING[1], departure_min if departure_min is not None else EVENING[1])

        city_pois = [
            p for p in _filter_pois(pois, input_.taboos)
            if p.get("city") == city and p.get("id") not in used_pois
        ]
        # 首尾两天留给往返交通，点位取下限；中间整天取上限，这是「边缘日轻、中间日满」的基本节奏
        is_edge = day_index == 1 or day_index == input_.day_count
        if end_min <= start_min:
            count = 0
        elif is_edge:
            count = min(style.min_poi, len(city_pois))
        else:
            count = min(style.max_poi, len(city_pois))
        anchor_hotel = _hotel_for(city, hotels, input_.near_scenic, (None, None), budget_level)
        anchor = ((anchor_hotel or {}).get("latitude"), (anchor_hotel or {}).get("longitude"))
        picked = _pick_pois(city_pois, count, style, anchor[0], anchor[1])

        day_restaurants = _restaurants_for(city, restaurants, input_.local_food)
        items: list[dict] = []
        seq = 1

        def add_item(**kwargs) -> None:
            """向当天条目追加一条并自增序号；未给的字段用默认值补齐，保证所有条目字段齐整。

            seq 此处只代表插入顺序，稍后会在当天内按开始时间重排并重新编号。
            """
            nonlocal seq
            item = {
                "seq": seq,
                "period": kwargs.pop("period", "MORNING"),
                "item_type": kwargs.pop("item_type", "POI"),
                "ref_id": kwargs.pop("ref_id", None),
                "ref_name": kwargs.pop("ref_name", None),
                "start_time": kwargs.pop("start_time", None),
                "end_time": kwargs.pop("end_time", None),
                "duration_min": kwargs.pop("duration_min", None),
                "distance_km": kwargs.pop("distance_km", 0.0),
                "travel_min": kwargs.pop("travel_min", 0),
                "ticket_price": kwargs.pop("ticket_price", 0.0),
                "booking_required": kwargs.pop("booking_required", 0),
                "booking_advance_days": kwargs.pop("booking_advance_days", None),
                "degrade_flag": kwargs.pop("degrade_flag", 0),
                "note": kwargs.pop("note", None),
                # 未显式声明的参数原样并入，供 _open_start/_lat 等仅排期使用的内部字段透传
                **kwargs,
            }
            items.append(item)
            seq += 1

        def _window_free(span: tuple[int, int]) -> bool:
            """判断时间段是否与已有条目冲突；无起止时间的条目跳过，不参与占位。"""
            for item in items:
                if not item.get("start_time") or not item.get("end_time"):
                    continue
                s, e = to_minutes(item["start_time"]), to_minutes(item["end_time"])
                if s < span[1] and span[0] < e:
                    return False
            return True

        def _find_gap(earliest: int, latest_end: int, duration: int = MEAL_MINUTES) -> int | None:
            """在 [earliest, latest_end] 内找到第一个可容纳正餐的空档。

            候选起点取「最早允许时间」与「已有条目结束时间」，按时间升序试放，先到先得。
            """
            candidates = {max(earliest, start_min)}
            for item in items:
                if item.get("start_time") and item.get("end_time"):
                    end = to_minutes(item["end_time"])
                    if earliest < end < latest_end:
                        candidates.add(end)
            for begin in sorted(candidates):
                if begin + duration <= latest_end and _window_free((begin, begin + duration)):
                    return begin
            return None

        def add_meal(begin: int, label: str) -> None:
            """在指定时刻插入一顿正餐，按 meal_cursor 轮换同城餐厅并接续距离基准点。

            没有餐厅数据时仍插入一条降级条目，保证「每天有午餐/晚餐」的结构完整，
            同时让用户看到缺失提示，而不是凭空消失。
            """
            nonlocal prev_lat, prev_lon
            meal = day_restaurants[meal_cursor.get(city, 0) % len(day_restaurants)] if day_restaurants else None
            meal_cursor[city] = meal_cursor.get(city, 0) + 1
            dist = haversine_km(prev_lat, prev_lon, (meal or {}).get("latitude"), (meal or {}).get("longitude"))
            # 人均缺失（如高德来源未返回 cost）时不写「人均 0 元」，改为提示以门店为准
            meal_price = float((meal or {}).get("avg_price") or 0)
            if meal and meal_price:
                meal_note = (
                    f"{label}：人均约 {meal_price:.0f} 元 · 招牌 {meal.get('signature_dish') or '当地风味'}"
                )
            elif meal:
                meal_note = f"{label}：{meal.get('name')}，人均以门店为准"
            else:
                meal_note = f"{label}美食服务不可用，请出行前确认餐厅"
            add_item(
                period="MEAL", item_type="RESTAURANT",
                ref_id=(meal or {}).get("id"), ref_name=(meal or {}).get("name") or "餐饮信息待确认",
                start_time=from_minutes(begin), end_time=from_minutes(begin + MEAL_MINUTES),
                duration_min=MEAL_MINUTES, distance_km=dist, travel_min=travel_minutes(dist),
                ticket_price=meal_price,
                degrade_flag=0 if meal else 1,
                note=meal_note,
            )
            prev_lat, prev_lon = (meal or {}).get("latitude"), (meal or {}).get("longitude")

        # 单时间轴顺序排期：从当天可用时间起依次安放景点，排不下的留待后续日期
        cursor = start_min
        prev_lat, prev_lon = anchor
        lunch_done = dinner_done = False
        for poi in picked:
            # 到达正餐时段时先用餐，再继续后续点位
            if not lunch_done and LUNCH[0] <= cursor < LUNCH[1]:
                add_meal(cursor, "午餐")
                lunch_done = True
                cursor += MEAL_MINUTES
                # 风格要求午休时，午餐后固定休息 1 小时，后续点位整体顺延，避免下午连续赶路
                if style.nap_required:
                    add_item(
                        period="NOON", item_type="REST", ref_name="午休",
                        start_time=from_minutes(cursor),
                        end_time=from_minutes(cursor + NAP_MINUTES),
                        duration_min=NAP_MINUTES, travel_min=0,
                        note="按所选风格安排 1 小时午休",
                    )
                    cursor += NAP_MINUTES
            if not dinner_done and DINNER[0] <= cursor < DINNER[1]:
                add_meal(cursor, "晚餐")
                dinner_done = True
                cursor += MEAL_MINUTES

            # 停留时长 = 建议游览 + 排队；开放时间作为最早的硬约束，二者共同决定到达时刻
            duration = int(poi.get("suggest_duration_min") or 120) + int(poi.get("queue_minutes") or 0)
            open_start = to_minutes(poi.get("open_time_start"), 0)
            dist = haversine_km(prev_lat, prev_lon, poi.get("latitude"), poi.get("longitude"))
            travel = travel_minutes(dist)
            earliest = max(cursor + travel, open_start)
            if earliest + duration > end_min:
                # 放不下就停：保留已有点位，剩余点位顺延到该城市后续日期（受 used_pois 约束自然复用）
                break
            add_item(
                period=_period_of(earliest), item_type="POI",
                ref_id=poi.get("id"), ref_name=poi.get("name"),
                start_time=from_minutes(earliest), end_time=from_minutes(earliest + duration),
                duration_min=duration, distance_km=dist, travel_min=travel,
                ticket_price=float(poi.get("ticket_price") or 0),
                booking_required=int(poi.get("booking_required") or 0),
                booking_advance_days=poi.get("booking_advance_days"),
                degrade_flag=int(poi.get("degrade_flag") or 0),
                note=(f"{poi.get('open_time_desc') or ''} · 需提前 {poi.get('booking_advance_days')} 天预约"
                      if poi.get("booking_required") else poi.get("open_time_desc")),
                _open_start=poi.get("open_time_start"), _open_end=poi.get("open_time_end"),
                _lat=poi.get("latitude"), _lon=poi.get("longitude"),
            )
            used_pois.add(poi.get("id"))
            cursor = earliest + duration
            prev_lat, prev_lon = poi.get("latitude"), poi.get("longitude")

        if not lunch_done:
            # 景点排完后仍有空档时补午餐；上限放宽到午餐窗结束后 1 小时，避免下午早段饿着
            lunch_begin = _find_gap(LUNCH[0], min(LUNCH[1] + 60, end_min))
            if lunch_begin is not None:
                add_meal(lunch_begin, "午餐")
                # 补出来的午餐同样要留午休，且必须落在当天结束前、不与已有条目重叠
                if style.nap_required:
                    nap_begin = lunch_begin + MEAL_MINUTES
                    if nap_begin + NAP_MINUTES <= end_min and _window_free(
                        (nap_begin, nap_begin + NAP_MINUTES)
                    ):
                        add_item(
                            period="NOON", item_type="REST", ref_name="午休",
                            start_time=from_minutes(nap_begin),
                            end_time=from_minutes(nap_begin + NAP_MINUTES),
                            duration_min=NAP_MINUTES, travel_min=0,
                            note="按所选风格安排 1 小时午休",
                        )
        if not dinner_done:
            dinner_begin = _find_gap(DINNER[0], min(EVENING[1], end_min))
            if dinner_begin is not None:
                add_meal(dinner_begin, "晚餐")

        # 交通条目（与 t_trip_transport 对应，便于行程单按天展示）
        # 放在景点与正餐之后追加，再由统一排序归位，这样跨城日的班次能落到正确的时间槽
        for leg in legs:
            if leg.get("_target_day") != day_index:
                continue
            dep_t = (leg.get("dep_time") or "")[11:16] or None
            arr_t = (leg.get("arr_time") or "")[11:16] or None
            add_item(
                period="MORNING" if to_minutes(dep_t, 9 * 60) < 12 * 60 else "AFTERNOON",
                item_type="TRANSPORT", ref_id=None,
                ref_name=f"{leg['from_city']} → {leg['to_city']}",
                start_time=dep_t, end_time=arr_t, duration_min=leg.get("duration_min"),
                ticket_price=float(leg.get("price") or 0), booking_required=1,
                booking_advance_days=1, degrade_flag=leg.get("degrade_flag") or 0,
                note=leg.get("transfer_desc") or ("班次信息待确认" if leg.get("degrade_flag") else None),
            )

        # 兜底：整天没有任何景点且不是返程日时，用「自由活动」占位，保证每天都有可展示内容
        if not any(i["item_type"] == "POI" for i in items) and day_index != input_.day_count:
            add_item(
                period="AFTERNOON", item_type="FREE", ref_name="自由活动（信息待确认）",
                start_time=from_minutes(max(start_min, AFTERNOON[0])),
                end_time=from_minutes(min(end_min, AFTERNOON[1])),
                duration_min=max(0, min(end_min, AFTERNOON[1]) - max(start_min, AFTERNOON[0])),
                degrade_flag=1, note="实时景点信息不可用，已降级为自由活动，出行前请确认",
            )

        # 统一按开始时间重排并重新编号；无时间的条目排到最后（默认 24*60），避免 None 参与比较
        items.sort(key=lambda i: to_minutes(i.get("start_time"), 24 * 60))
        for idx, item in enumerate(items, 1):
            item["seq"] = idx

        # 天气按城市 + 日期精确匹配，匹配不到就记降级说明，不用相邻日预报顶替
        weather = None
        for row in weather_data.get(city, []):
            if str(row.get("forecast_date")) == day_date:
                weather = row
                break
        if weather is None:
            degrade_notes.append(f"第 {day_index} 天（{city}）天气信息待确认")

        day = {
            "day_index": day_index,
            "day_date": day_date,
            "city": city,
            "theme": _theme_for(day_index, city, items, input_.day_count),
            "pace": style.pace,
            "remark": _remark_for(day_index, input_.day_count, weather, departure_min),
            "weather": weather,
            "items": items,
            "lodging": None,
        }
        days.append(day)

        # 住宿：最后一晚不安排
        # 以当天最后一个有坐标的点位为锚点选酒店，让「离景区近」更贴合实际行程动线
        if day_index < input_.day_count:
            anchor_item = next((i for i in reversed(items) if i.get("_lat")), None)
            hotel = _hotel_for(
                city, hotels, input_.near_scenic,
                ((anchor_item or {}).get("_lat") or anchor[0], (anchor_item or {}).get("_lon") or anchor[1]),
                budget_level,
            )
            # 每间房按 2 人计，向上取整；单人出行也至少 1 间
            rooms = max(1, (input_.people + 1) // 2)
            if hotel:
                night_price = float(hotel.get("price_min") or hotel.get("price_max") or 0)
                distance = haversine_km(
                    (anchor_item or {}).get("_lat"), (anchor_item or {}).get("_lon"),
                    hotel.get("latitude"), hotel.get("longitude"),
                )
                lodging = {
                    "hotel_id": hotel.get("id"),
                    "hotel_name": hotel.get("name"),
                    "room_type": hotel.get("room_type"),
                    "check_in": day_date,
                    "check_out": _date_of(start, day_index),
                    "nights": 1,
                    "price_per_night": night_price,
                    "rooms": rooms,
                    "total_price": round(night_price * rooms, 2),
                    "distance_to_scenic": distance,
                    "score": hotel.get("score"),
                    "degrade_flag": 0,
                    "data_source": hotel.get("data_source"),
                }
            else:
                # 无酒店数据时仍保留一行住宿占位并计 0 元，避免预算与行程单出现「缺一晚」的错觉
                lodging = {
                    "hotel_id": None, "hotel_name": "住宿信息待确认", "room_type": None,
                    "check_in": day_date, "check_out": _date_of(start, day_index),
                    "nights": 1, "price_per_night": 0, "rooms": rooms, "total_price": 0,
                    "distance_to_scenic": None, "score": None, "degrade_flag": 1,
                }
                degrade_notes.append(f"第 {day_index} 晚（{city}）住宿信息待确认")
            day["lodging"] = lodging
            lodging_rows.append(lodging)

    # 预算在全部日期排完后统一核算：此时交通腿、住宿、门票、餐饮都已落定，避免边排边算的漂移
    budget = _budget(days, legs, input_, budget_level)
    # 预算硬约束：超支时先砍收费景点、再降住宿档次，尽量把总费用压回预算内
    budget = _fit_budget(days, legs, hotels, input_, budget_level, budget)
    for leg in legs:
        # _target_day 只用于逐日分拣交通条目，落库前必须清掉，否则会污染交通表字段映射
        leg.pop("_target_day", None)

    plan = {
        "trip": {
            "title": input_.title or f"{input_.origin}出发 {(' / '.join(input_.dest_cities))} {input_.day_count}天{input_.day_count - 1}晚{style.name}行",
            "origin_city": input_.origin,
            "dest_cities": " / ".join(input_.dest_cities),
            "day_count": input_.day_count,
            "night_count": input_.day_count - 1,
            "people_count": input_.people,
            "budget_total": float(input_.budget_total) if input_.budget_total else None,
            "budget_level": budget_level,
            "style_code": input_.style_code,
            "style_name": style.name,
            "transport_mode": input_.transport_mode,
            "taboos": ",".join(input_.taboos) if input_.taboos else None,
            "start_date": start.isoformat(),
        },
        "days": days,
        "transports": legs,
        "budget": budget,
        # degrade_notes 去重保序；degrade_flag 同时看「行程内缺失」与「工具整体降级」，任一存在即视为降级
        "degrade_notes": list(dict.fromkeys(degrade_notes)),
        "degrade_flag": bool(degrade_notes) or bool(tools.degraded_types),
        "tool_calls": tools.calls,
        "trace_id": tools.trace_id,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "meta": {
            "style": style.code,
            "degraded_tools": tools.degraded_types,
            "source_notice": "价格、班次、房态、开放时间均来自工具返回并附查询时间；缺失项标注「信息待确认」，系统不做估算替代。",
        },
    }
    issues = validate_plan(plan, style)

    # 校验完成后再清理仅用于排期的内部字段
    # 顺序不能反：validate_plan 依赖 _open_start/_open_end 做开放时间校验
    for day in days:
        for item in day["items"]:
            for key in ("_open_start", "_open_end", "_lat", "_lon"):
                item.pop(key, None)

    plan["issues"] = issues
    # 只有 ERROR 会否决可保存性；WARN 保留在 issues 里供前端提示
    plan["valid_flag"] = not any(i["level"] == "ERROR" for i in issues)
    return plan


def _theme_for(day_index: int, city: str, items: list[dict], total: int) -> str:
    """生成当天主题：返程日固定「返程」，有点位则取前两个景点名，有交通则标「转场」，否则自由活动。"""
    if day_index == total:
        return "返程"
    names = [i["ref_name"] for i in items if i.get("item_type") == "POI"]
    if names:
        return f"{city} · " + " / ".join(names[:2])
    if any(i.get("item_type") == "TRANSPORT" for i in items):
        return f"转场 {city}"
    return f"{city} 自由活动"


def _remark_for(day_index: int, total: int, weather: dict | None, departure_min) -> str | None:
    """生成当天备注：穿衣提示来自天气工具，返程日额外提醒预留去车站/机场的时间。"""
    notes = []
    if weather:
        tips = weather.get("dressing_tip")
        if tips:
            notes.append(tips)
    if day_index == total and departure_min:
        notes.append("预留充足时间前往车站 / 机场")
    return "；".join(notes) or None


def _cheapest_hotel(city: str, hotels: list[dict], current_price: float) -> dict | None:
    """取该城市单价最低且有房量的酒店；不比现价便宜就返回 None，避免无意义的替换。"""
    options = [h for h in hotels if h.get("city") == city and (h.get("available_rooms") or 0) > 0]
    options = options or [h for h in hotels if h.get("city") == city]
    if not options:
        return None
    best = min(options, key=lambda h: float(h.get("price_min") or 0))
    return best if float(best.get("price_min") or 0) < current_price else None


def _apply_floor_fares(legs: list[dict]) -> list[str]:
    """机票只有估算区间，预算核算取的是区间中位数，容易把「其实买得到」的方案误判为超支。

    这里只把航班腿改成区间最低价重新计价，不删景点、不降住宿，对行程内容零损伤；
    高铁等有确切票价的腿不动，缺 price_min 的腿也不动，避免凭空造出一个价格。
    """
    notes: list[str] = []
    for leg in legs:
        if leg.get("transport_type") != "FLIGHT":
            continue
        floor = leg.get("price_min")
        current = leg.get("price")
        # 没有下限或没有当前价时保持原值：前者无法重算，后者说明这段根本没取到票价
        if floor is None or current is None:
            continue
        floor = float(floor)
        if floor <= 0 or floor >= float(current):
            continue
        leg["price"] = floor
        leg["price_basis"] = "MIN"
        notes.append(
            f"{leg.get('from_city')}→{leg.get('to_city')} 航班改按区间最低价 "
            f"{floor:.0f} 元/人计入预算"
        )
    return notes


def _fit_budget(days: list[dict], legs: list[dict], hotels: list[dict], input_: PlanInput,
                level: str, budget: dict) -> dict:
    """把超支方案往预算内压：机票先按最低价重算，再砍收费景点，最后降住宿档次。

    顺序取舍：机票重算只换计价口径、不动行程内容，代价最小，所以放在第一轮；
    景点可逆且不影响既定班次，对体验损害次之；住宿降档改变居住品质，放到最后。
    最多 8 轮防止极端预算下反复削减；压到底仍超支时如实保留结论，
    由 fit_hint 说明缺口主要来自交通，而不是假装达标。
    """
    limit = budget.get("budget_total")
    if not limit:
        return budget
    people = max(input_.people, 1)
    rooms = max(1, (people + 1) // 2)
    fit_notes: list[str] = []
    # 第一轮：机票按区间最低价重算。中位数计价会高估预算，先还原到可售下限再决定砍不砍内容
    fare_notes = _apply_floor_fares(legs)
    fare_applied = bool(fare_notes)
    if fare_applied:
        budget = _budget(days, legs, input_, level)
        fit_notes.extend(fare_notes)
    for _ in range(8):
        if budget["total"] <= limit:
            break
        priced = [
            item for day in days for item in day["items"]
            if item.get("item_type") == "POI" and float(item.get("ticket_price") or 0) > 0
        ]
        if priced:
            item = max(priced, key=lambda i: float(i.get("ticket_price") or 0))
            saved = float(item.get("ticket_price") or 0) * people
            item["item_type"] = "FREE"
            item["ticket_price"] = 0.0
            item["degrade_flag"] = 1
            item["note"] = "为控制在预算内改为自由活动，可自行前往"
            fit_notes.append(f"把「{item.get('ref_name')}」改为自由活动（省约 {saved:.0f} 元）")
            budget = _budget(days, legs, input_, level)
            continue

        changed = False
        for day in days:
            lodging = day.get("lodging") or {}
            city = day.get("city")
            if not city or not lodging.get("hotel_name"):
                continue
            cheapest = _cheapest_hotel(city, hotels, float(lodging.get("price_per_night") or 0))
            if not cheapest:
                continue
            price = float(cheapest.get("price_min") or 0)
            lodging.update({
                "hotel_id": cheapest.get("id"),
                "hotel_name": cheapest.get("name"),
                "room_type": cheapest.get("room_type"),
                "price_per_night": price,
                "total_price": round(price * rooms, 2),
                "score": cheapest.get("score"),
            })
            changed = True
            # 同城多晚通常降到同一家，说明只记一次，避免 front 端看到 4 条重复文案
            note = f"{city} 住宿降为「{cheapest.get('name')}」（{price:.0f} 元/晚）"
            if note not in fit_notes:
                fit_notes.append(note)
        if not changed:
            break
        budget = _budget(days, legs, input_, level)

    if fit_notes:
        budget["fit_notes"] = fit_notes
    # 后续轮次会重算 budget 覆盖整个字典，所以标记要等最终结果出来再写回
    if fare_applied:
        budget["fare_floor"] = True
    remaining = round(budget["total"] - limit, 2)
    if remaining > 0:
        budget["fit_hint"] = f"已尽力压缩，仍超预算约 {remaining:.0f} 元，缺口主要来自往返交通"
    return budget


def _budget(days: list[dict], legs: list[dict], input_: PlanInput, level: str) -> dict:
    """汇总四类花费并给出超支判断与建议。

    口径：交通与门票、餐饮按人数放大，住宿已含房间数，故不再乘人数；
    餐饮借用条目上的 ticket_price 字段存人均餐费，这是字段复用，不是语义混淆。
    """
    people = max(input_.people, 1)
    transport = round(sum(float(leg.get("price") or 0) for leg in legs) * people, 2)
    lodging = round(sum(float((day.get("lodging") or {}).get("total_price") or 0) for day in days), 2)
    tickets = round(sum(
        float(item.get("ticket_price") or 0) * people
        for day in days for item in day["items"] if item.get("item_type") == "POI"
    ), 2)
    meals = round(sum(
        float(item.get("ticket_price") or 0) * people
        for day in days for item in day["items"] if item.get("item_type") == "RESTAURANT"
    ), 2)
    total = round(transport + lodging + tickets + meals, 2)
    budget = float(input_.budget_total) if input_.budget_total else None
    # 未设置预算时不计算超支，避免把「没填预算」误报成「超支 0 元」
    over = round(total - budget, 2) if budget and total > budget else 0.0
    suggestions: list[str] = []
    if over:
        suggestions.append(f"当前方案超出预算约 {over:.0f} 元，可将部分住宿调整为经济型，或减少 1 个收费景点")
        suggestions.append("优先选择高铁 / 动车并在非高峰时段出行，可进一步压缩交通成本")
    return {
        "transport": transport,
        "lodging": lodging,
        "tickets": tickets,
        "meals": meals,
        "total": total,
        "per_person": round(total / people, 2),
        "budget_total": budget,
        "budget_level": level,
        "over_budget": over > 0,
        "over_amount": over,
        # status 三态：OVER 超支 / IN 在预算内 / NO_BUDGET 未设预算
        "status": "OVER" if over > 0 else ("IN" if budget else "NO_BUDGET"),
        "suggestions": suggestions,
    }
