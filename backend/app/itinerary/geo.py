# 地理与时间小工具：行程引擎排期、校验、导出共用的最底层函数。
# 输入是经纬度或 HH:MM 字符串，输出公里数 / 分钟数 / time 对象；无外部依赖、纯函数。
# 近似假设：距离用球面直线距离，通勤时间按经验公式估算，均用于排序与粗校验，不作为真实导航依据。
import math
import re
from datetime import time

EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float | None, lon1: float | None,
                 lat2: float | None, lon2: float | None) -> float:
    """两点球面距离（公里，保留 2 位）；任一坐标缺失返回 0。

    返回 0 而非 None 是刻意的：调用方用它做排序键，0 表示「未知按最近处理」，避免 None 参与比较报错。
    注意这是直线距离，不含路网绕行系数，跨山跨海的实际里程会明显偏大。
    """
    if None in (lat1, lon1, lat2, lon2):
        return 0.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)  # type: ignore[operator]
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a)), 2)


def travel_minutes(km: float) -> int:
    """按距离粗估市内通勤分钟数：短途按 4 分钟/公里，长途按 2.2 分钟/公里再补 5 分钟。

    分段的原因：短距离主要受起步、停车、步行影响，单位成本更高；长距离更接近平均车速。
    这是经验拟合而非真实路况，仅用于排期留白，不对外承诺准点。
    """
    if km <= 0:
        return 0
    if km <= 3:
        return max(5, int(km * 4))
    return int(km * 2.2) + 5


def parse_time(value) -> time | None:
    """把 time 对象或「H:MM[:SS]」字符串解析为 time；无法解析返回 None。

    小时、分钟都取模，容忍 24:00 这类边界写法，避免跨天数据导致异常。
    """
    if value is None:
        return None
    if isinstance(value, time):
        return value
    text = str(value)
    m = re.match(r"(\d{1,2}):(\d{2})", text)
    if not m:
        return None
    return time(int(m.group(1)) % 24, int(m.group(2)) % 60)


def to_minutes(value: str | time | None, default: int = 0) -> int:
    """时间转「当天第几分钟」，便于比较与加减；解析失败时返回 default（可指定为 24*60 用于排序置后）。"""
    t = parse_time(value)
    if t is None:
        return default
    return t.hour * 60 + t.minute


def from_minutes(minutes: int) -> str:
    """分钟数转「HH:MM」字符串，并夹取到 [00:00, 23:59]，防止排期溢出到非法时间。"""
    minutes = max(0, min(minutes, 23 * 60 + 59))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def overlap(start_a: str, end_a: str, start_b: str, end_b: str) -> bool:
    """判断两个时段是否重叠；首尾相接（A 结束即 B 开始）不算冲突，符合行程排期的连续安排预期。"""
    return to_minutes(start_a) < to_minutes(end_b) and to_minutes(start_b) < to_minutes(end_a)
