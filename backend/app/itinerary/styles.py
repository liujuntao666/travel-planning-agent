# 行程风格配置：决定每天排几个景点、按什么节奏、偏好哪类点位，是引擎的可调参数层。
# 输入是风格码（来自槽位 STYLE），输出 StyleConfig；优先读数据库配置表，缺失时回退内置默认。
# 关键不变量：任何风格码都必须能拿到一份可用配置，未知码统一落到 COMMON，避免引擎因空配置崩溃。
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import TripStyle

# 元组字段顺序：名称、每日最少点位、每日最多点位、节奏、品类权重串、单日移动上限(km)、是否需午休
# 权重串形如「景观:3,街区:2」，键是 POI.category 的子串，值越大排序越靠前
DEFAULT_STYLES = {
    "COMMON": ("均衡", 1, 2, "适中", "景观:2,街区:2,博物馆:1", 120, 0),
    "RELAX": ("休闲", 1, 2, "宽松", "景观:3,街区:2,咖啡馆:1", 100, 0),
    "COUPLE": ("情侣", 1, 2, "宽松", "景观:3,街区:2,咖啡馆:2", 100, 0),
    "FAMILY": ("家庭", 2, 2, "宽松", "亲子乐园:3,动植物园:2,博物馆:2", 90, 1),
    "KIDS": ("亲子", 2, 2, "宽松", "亲子乐园:3,动植物园:2,博物馆:2", 90, 1),
    "HIKE": ("徒步", 1, 3, "紧凑", "自然线路:3,山野:2", 150, 0),
    "PHOTO": ("摄影", 1, 3, "紧凑", "日出日落机位:3,景观:2", 150, 0),
    "FOOD": ("美食", 2, 2, "随餐安排", "市集:3,老字号:2,小吃街:2", 80, 0),
}


@dataclass
class StyleConfig:
    """一种行程风格的全部可调参数；min_poi/max_poi 是引擎每日点位数的上下界。"""
    code: str
    name: str
    min_poi: int
    max_poi: int
    pace: str
    weights: dict[str, int] = field(default_factory=dict)
    drive_limit_km: float = 120.0
    nap_required: bool = False
    description: str = ""

    def weight_for(self, category: str | None) -> int:
        """按品类取权重：权重键是 category 的子串，命中第一个即返回，未命中按 1（中性）处理。

        子串匹配让「自然线路/山野」这类粗粒度配置也能覆盖具体类目，代价是键顺序影响结果。
        """
        if not category:
            return 1
        for key, value in self.weights.items():
            if key and key in category:
                return value
        return 1


def _parse_weights(raw: str | None) -> dict[str, int]:
    """解析「键:值,键:值」形式的权重串；非法片段静默跳过，保证脏配置不阻断排期。"""
    if not raw:
        return {}
    result = {}
    for part in raw.split(","):
        if ":" in part:
            key, _, value = part.partition(":")
            try:
                result[key.strip()] = int(value.strip())
            except ValueError:
                continue
    return result


def get_style(db: Session, code: str) -> StyleConfig:
    """按风格码取配置：数据库优先，缺失或字段为空时用内置默认补齐；未知码回落 COMMON。

    数据库行的可空字段用 or 兜底，避免运营漏填导致引擎拿到 None 后参与数值比较报错。
    """
    row = db.scalar(select(TripStyle).where(TripStyle.style_code == code, TripStyle.deleted == 0))
    if row:
        return StyleConfig(
            code=row.style_code,
            name=row.style_name,
            min_poi=row.min_poi_per_day or 1,
            max_poi=row.max_poi_per_day or 2,
            pace=row.pace or "宽松",
            weights=_parse_weights(row.poi_weight),
            drive_limit_km=float(row.drive_limit_km or 120),
            nap_required=bool(row.nap_required),
            description=row.description or "",
        )
    name, min_poi, max_poi, pace, raw, limit, nap = DEFAULT_STYLES.get(code, DEFAULT_STYLES["COMMON"])
    return StyleConfig(code, name, min_poi, max_poi, pace, _parse_weights(raw), float(limit), bool(nap))
