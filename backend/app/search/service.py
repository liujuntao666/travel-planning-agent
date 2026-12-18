"""全文搜索：Elasticsearch 优先，数据库 LIKE 兜底。

设计目标：
- 搜索是增强能力，ES 未配置、启动中或故障时不能让接口 500，必须自动降级到数据库；
- 中文不依赖 IK 插件：使用 ES 内置 ngram tokenizer（2~4 字），开箱即可搜「古城」「烧烤」；
- 索引内容与资源接口同源，支持景点/酒店/餐饮/锦囊四类聚合搜索；
- 资源变化不频繁，采用「启动 + 定时全量重建索引」而不是逐条双写，逻辑更简单、结果可重放。
"""
# ══════════════════════════════════════════════════════════════════
# 全文检索
# ── 实现说明 ────────────────────────────────────────────────────
#   * 索引与数据库一致性：启动时全量重建，之后每 10 分钟重建；索引不存在时自动创建。
#   * 分页：_search_es 使用 from/size；需要深分页时改用 search_after，并补充唯一排序键与 PIT。
#   * 分词器：ES 内置 ngram（2~4 字），不依赖 IK 插件。
#   * 相关性排序：multi_match 字段权重 + operator=and；字段类型在 mappings 中定义。
# ── 当前边界 ────────────────────────────────────────────────────
#   * 当前未实现 search_after，只支持普通 from/size 分页；
#   * 删除不同步、mapping 变更需重建；后续可用版本化索引 + alias 原子切换；
#   * ES 未配置/故障时自动回退数据库 LIKE，接口仍返回 200。
# ══════════════════════════════════════════════════════════════════
import json
import time
from datetime import datetime

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.db import SessionLocal
from app.common.logging import get_logger
from app.models import Hotel, Poi, Restaurant, TravelTips

log = get_logger(__name__)

TYPE_LABELS = {"poi": "景点", "hotel": "酒店", "restaurant": "餐饮", "tips": "锦囊"}
TYPE_ORDER = {"poi": 0, "hotel": 1, "restaurant": 2, "tips": 3}

# ngram 2~4 字：不依赖 IK 分词插件，中文任意 2~4 字片段都能命中
INDEX_BODY = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        # ngram 2~4 需要放宽 ES 默认的 max_ngram_diff=1，否则建索引直接 400
        "index": {"max_ngram_diff": 4},
        "analysis": {
            "tokenizer": {
                "zh_ngram_tokenizer": {
                    "type": "ngram",
                    "min_gram": 2,
                    "max_gram": 4,
                    "token_chars": ["letter", "digit"],
                }
            },
            "analyzer": {
                "zh_ngram": {
                    "type": "custom",
                    "tokenizer": "zh_ngram_tokenizer",
                    "filter": ["lowercase"],
                }
            },
        },
    },
    "mappings": {
        "properties": {
            "resource_type": {"type": "keyword"},
            "resource_id": {"type": "integer"},
            "code": {"type": "keyword"},
            "name": {
                "type": "text",
                "analyzer": "zh_ngram",
                "search_analyzer": "zh_ngram",
                "fields": {"keyword": {"type": "keyword"}},
            },
            "city": {
                "type": "text",
                "analyzer": "zh_ngram",
                "fields": {"keyword": {"type": "keyword"}},
            },
            "category": {"type": "text", "analyzer": "zh_ngram"},
            "content": {"type": "text", "analyzer": "zh_ngram"},
            "tags": {"type": "text", "analyzer": "zh_ngram"},
            "summary": {"type": "text", "analyzer": "zh_ngram"},
            "price": {"type": "scaled_float", "scaling_factor": 100},
            "rating": {"type": "float"},
            "updated_at": {"type": "date"},
        }
    },
}


def _es_enabled() -> bool:
    return bool(settings.elasticsearch_url) and settings.search_backend != "db"


def _client(timeout: float | None = None) -> httpx.Client:
    return httpx.Client(
        base_url=settings.elasticsearch_url.rstrip("/"),
        timeout=timeout or settings.elasticsearch_timeout_s,
    )


def _ensure_index(client: httpx.Client) -> None:
    # 索引不存在才创建；已有索引不删，避免每次重建都丢数据
    index = settings.elasticsearch_index
    head = client.head(f"/{index}")
    if head.status_code == 404:
        created = client.put(f"/{index}", json=INDEX_BODY)
        if created.status_code not in (200, 201):
            raise RuntimeError(f"创建索引失败：{created.status_code} {created.text[:200]}")


def _resource_docs(db: Session):
    """把四类资源摊平成待索引文档；文档 id 用「类型:主键」，重复重建幂等。"""
    # 文档 id 用 类型:主键（poi:1 / hotel:3），_bulk 写入天然幂等
    now = datetime.now().isoformat(timespec="seconds")
    for row in db.scalars(select(Poi).where(Poi.deleted == 0)):
        yield {
            "resource_type": "poi",
            "resource_id": row.id,
            "code": row.poi_code,
            "name": row.name,
            "city": row.city,
            "category": row.category,
            "content": " ".join(
                item for item in (row.address, row.open_time_desc, row.category) if item
            ),
            "tags": row.category,
            "summary": f"{row.city or ''} · {row.category or '景点'}"
                       + (f" · ¥{float(row.ticket_price):.0f}" if row.ticket_price else ""),
            "price": float(row.ticket_price or 0),
            "rating": float(row.rating or 0),
            "updated_at": (row.query_time or datetime.now()).isoformat(timespec="seconds"),
        }
    for row in db.scalars(select(Hotel).where(Hotel.deleted == 0)):
        yield {
            "resource_type": "hotel",
            "resource_id": row.id,
            "code": row.hotel_code,
            "name": row.name,
            "city": row.city,
            "category": row.hotel_type,
            "content": " ".join(
                item for item in (row.address, row.room_type, row.hotel_type) if item
            ),
            "tags": row.hotel_type,
            "summary": f"{row.city or ''} · {row.room_type or '酒店'}"
                       + (f" · ¥{float(row.price_min):.0f} 起" if row.price_min else ""),
            "price": float(row.price_min or 0),
            "rating": float(row.score or 0),
            "updated_at": (row.query_time or datetime.now()).isoformat(timespec="seconds"),
        }
    for row in db.scalars(select(Restaurant).where(Restaurant.deleted == 0)):
        yield {
            "resource_type": "restaurant",
            "resource_id": row.id,
            "code": row.restaurant_code,
            "name": row.name,
            "city": row.city,
            "category": row.category,
            "content": " ".join(
                item for item in (row.address, row.category, row.signature_dish) if item
            ),
            "tags": f"{row.category or ''} {row.signature_dish or ''}".strip(),
            "summary": f"{row.city or ''} · {row.category or '餐饮'}"
                       + (f" · 人均 ¥{float(row.avg_price):.0f}" if row.avg_price else ""),
            "price": float(row.avg_price or 0),
            "rating": float(row.score or 0),
            "updated_at": (row.query_time or datetime.now()).isoformat(timespec="seconds"),
        }
    for row in db.scalars(
        select(TravelTips).where(TravelTips.deleted == 0, TravelTips.status == 1)
    ):
        yield {
            "resource_type": "tips",
            "resource_id": row.id,
            "code": row.tips_code,
            "name": row.title,
            "city": row.city or "通用",
            "category": row.category,
            "content": row.content,
            "tags": row.tags,
            "summary": f"{row.city or '通用'} · {row.category or '锦囊'}"
                       + (f" · {row.content[:40]}" if row.content else ""),
            "price": 0,
            "rating": 0,
            "updated_at": (getattr(row, "query_time", None) or row.updated_at
                           or datetime.now()).isoformat(timespec="seconds"),
        }
    log.debug("search docs prepared at %s", now)


def refresh_search_index() -> dict:
    """全量重建 ES 索引：启动时调用一次，之后由定时任务周期刷新。"""
    # 全量重建入口；启动、每 10 分钟、管理员手动都走这里
    if not _es_enabled():
        return {"enabled": False, "indexed": 0}
    started = time.perf_counter()
    counts = {key: 0 for key in TYPE_LABELS}
    try:
        with _client(timeout=max(settings.elasticsearch_timeout_s, 5.0)) as client:
            _ensure_index(client)
            with SessionLocal() as db:
                lines: list[str] = []
                for doc in _resource_docs(db):
                    resource_type = doc["resource_type"]
                    counts[resource_type] += 1
                    lines.append(json.dumps(
                        {"index": {"_index": settings.elasticsearch_index,
                                   "_id": f"{resource_type}:{doc['resource_id']}"}},
                        ensure_ascii=False,
                    ))
                    lines.append(json.dumps(doc, ensure_ascii=False))
            if lines:
                body = "\n".join(lines) + "\n"
                response = client.post(
                    f"/{settings.elasticsearch_index}/_bulk",
                    content=body.encode("utf-8"),
                    params={"refresh": "true"},
                    headers={"Content-Type": "application/x-ndjson"},
                )
                response.raise_for_status()
                errors = response.json().get("errors")
                if errors:
                    log.warning("search_bulk_partial_errors: %s", response.text[:300])
        summary = {
            "enabled": True,
            "indexed": sum(counts.values()),
            "counts": counts,
            "cost_ms": int((time.perf_counter() - started) * 1000),
        }
        log.info("search_index_refreshed %s", summary)
        return summary
    except Exception as exc:  # noqa: BLE001
        # ES 故障不影响业务，搜索会自动降级到数据库
        log.warning("search_index_refresh_failed: %s", exc)
        return {"enabled": True, "indexed": 0, "error": str(exc)[:200]}


def refresh_search_index_with_retry(attempts: int = 5, delay_s: float = 3.0) -> dict:
    """启动阶段使用：ES 容器可能比后端晚几十秒就绪，失败后短暂重试。

    放在后台线程执行，避免拖慢应用启动；重试仍失败时由定时任务继续兜底。
    """
    result: dict = {"enabled": _es_enabled(), "indexed": 0}
    if not _es_enabled():
        return result
    for attempt in range(1, max(1, attempts) + 1):
        result = refresh_search_index()
        if result.get("indexed") or result.get("enabled") is False:
            return result
        if attempt < attempts:
            log.info("search_index_retry %d/%d after %ss", attempt, attempts, delay_s)
            time.sleep(delay_s)
    return result


def _db_items(db: Session, keyword: str, kind: str | None) -> list[dict]:
    """数据库兜底：对四类资源做 LIKE 匹配，按「名称精确 > 前缀 > 包含 > 评分」排序。"""
    # ES 不可用时回退到 MySQL LIKE，按名称匹配程度手工打分
    items: list[dict] = []

    def add(resource_type: str, row, name: str, city, category, content, summary,
            price, rating):
        if kind and kind != resource_type:
            return
        items.append({
            "type": resource_type,
            "type_label": TYPE_LABELS[resource_type],
            "id": row.id,
            "code": getattr(row, "poi_code", None) or getattr(row, "hotel_code", None)
                    or getattr(row, "restaurant_code", None) or getattr(row, "tips_code", None),
            "name": name,
            "city": city,
            "category": category,
            "summary": summary,
            "price": price,
            "rating": rating,
            "_text": content,
        })

    if not kind or kind == "poi":
        for row in db.scalars(
            select(Poi).where(
                Poi.deleted == 0,
                or_(Poi.name.contains(keyword), Poi.category.contains(keyword),
                    Poi.address.contains(keyword), Poi.city.contains(keyword)),
            ).limit(50)
        ):
            add("poi", row, row.name, row.city, row.category,
                f"{row.address or ''} {row.open_time_desc or ''}",
                f"{row.city or ''} · {row.category or '景点'}", float(row.ticket_price or 0),
                float(row.rating or 0))
    if not kind or kind == "hotel":
        for row in db.scalars(
            select(Hotel).where(
                Hotel.deleted == 0,
                or_(Hotel.name.contains(keyword), Hotel.room_type.contains(keyword),
                    Hotel.address.contains(keyword), Hotel.city.contains(keyword)),
            ).limit(50)
        ):
            add("hotel", row, row.name, row.city, row.hotel_type,
                f"{row.address or ''} {row.room_type or ''}",
                f"{row.city or ''} · {row.room_type or '酒店'}", float(row.price_min or 0),
                float(row.score or 0))
    if not kind or kind == "restaurant":
        for row in db.scalars(
            select(Restaurant).where(
                Restaurant.deleted == 0,
                or_(Restaurant.name.contains(keyword), Restaurant.category.contains(keyword),
                    Restaurant.signature_dish.contains(keyword),
                    Restaurant.city.contains(keyword)),
            ).limit(50)
        ):
            add("restaurant", row, row.name, row.city, row.category,
                f"{row.address or ''} {row.signature_dish or ''}",
                f"{row.city or ''} · {row.category or '餐饮'}", float(row.avg_price or 0),
                float(row.score or 0))
    if not kind or kind == "tips":
        for row in db.scalars(
            select(TravelTips).where(
                TravelTips.deleted == 0,
                TravelTips.status == 1,
                or_(TravelTips.title.contains(keyword), TravelTips.content.contains(keyword),
                    TravelTips.tags.contains(keyword), TravelTips.city.contains(keyword)),
            ).limit(50)
        ):
            add("tips", row, row.title, row.city or "通用", row.category,
                f"{row.content or ''} {row.tags or ''}",
                f"{row.city or '通用'} · {row.category or '锦囊'}", 0.0, 0.0)

    for item in items:
        name = item["name"] or ""
        if name == keyword:
            base = 100
        elif name.startswith(keyword):
            base = 80
        elif keyword in name:
            base = 65
        else:
            base = 40
        item["score"] = round(base + item["rating"], 2)
        item.pop("_text", None)
    items.sort(key=lambda item: (-item["score"], TYPE_ORDER.get(item["type"], 9), item["name"]))
    return items


def _es_item(hit: dict) -> dict:
    source = hit.get("_source") or {}
    return {
        "type": source.get("resource_type"),
        "type_label": TYPE_LABELS.get(source.get("resource_type"), ""),
        "id": source.get("resource_id"),
        "code": source.get("code"),
        "name": source.get("name"),
        "city": source.get("city"),
        "category": source.get("category"),
        "summary": source.get("summary"),
        "price": source.get("price"),
        "rating": source.get("rating"),
        "score": round(float(hit.get("_score") or 0), 2),
    }


def _search_es(keyword: str, kind: str | None, page: int, page_size: int) -> dict:
    # 相关性排序 = 字段权重（name^5 等）+ operator=and + filter + _score/rating 排序
    body: dict = {
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [{
                    "multi_match": {
                        "query": keyword,
                        "fields": ["name^5", "city^2", "category^2", "tags^2",
                                   "content", "summary"],
                        # ngram 会产生多个片段，operator=and 保证「所有片段都命中」，
                        # 避免搜「古城」把只含「古」的无关结果带出来
                        "operator": "and",
                    }
                }],
            }
        },
        # 当前是 from/size 普通分页；深分页才改 search_after
        # （search_after 需要唯一排序 tiebreaker，现有 _score+rating 并列多，要补 resource_id）
        "from": (page - 1) * page_size,
        "size": page_size,
        "sort": [{"_score": {"order": "desc"}},
                 {"rating": {"order": "desc", "missing": "_last"}}],
    }
    if kind:
        body["query"]["bool"]["filter"] = [{"term": {"resource_type": kind}}]
    with _client() as client:
        response = client.post(f"/{settings.elasticsearch_index}/_search", json=body)
        response.raise_for_status()
        payload = response.json()
    hits = payload.get("hits", {})
    total = hits.get("total", {})
    total_value = total.get("value", 0) if isinstance(total, dict) else int(total)
    return {
        "items": [_es_item(hit) for hit in hits.get("hits", [])],
        "total": total_value,
        "backend": "es",
        "degraded": False,
        "took_ms": payload.get("took", 0),
    }


def search_resources(keyword: str, kind: str | None = None, page: int = 1,
                     page_size: int = 10) -> dict:
    """统一搜索入口：ES 优先，失败或未启用时回退数据库。"""
    # ES 启用且关键词>=2 走 ES；单字、未配置、异常都自动回退数据库
    keyword = (keyword or "").strip()
    if not keyword:
        return {"items": [], "total": 0, "backend": "db", "degraded": False,
                "took_ms": 0, "page": page, "page_size": page_size}
    started = time.perf_counter()
    # 单个汉字在 ngram(2~4) 下无法生成 token，直接走数据库兜底
    if _es_enabled() and len(keyword) >= 2:
        try:
            result = _search_es(keyword, kind, page, page_size)
            result.update({"page": page, "page_size": page_size})
            return result
        except Exception as exc:  # noqa: BLE001
            log.warning("search_es_failed_fallback_db: %s", exc)
    with SessionLocal() as db:
        items = _db_items(db, keyword, kind)
    total = len(items)
    start = (page - 1) * page_size
    return {
        "items": items[start:start + page_size],
        "total": total,
        "backend": "db",
        "degraded": _es_enabled(),
        "took_ms": int((time.perf_counter() - started) * 1000),
        "page": page,
        "page_size": page_size,
    }


def search_status() -> dict:
    """搜索后端状态：ES 是否可用、索引文档数；前端/运维可据此判断降级。"""
    # 状态接口，前端用来显示「Elasticsearch / 数据库兜底」
    index = settings.elasticsearch_index
    if not _es_enabled():
        return {"backend": "db", "available": False, "index": index, "docs": 0,
                "enabled": False}
    try:
        with _client(timeout=2.0) as client:
            count = client.get(f"/{index}/_count")
            docs = count.json().get("count", 0) if count.status_code == 200 else 0
        return {"backend": "es", "available": True, "index": index, "docs": docs,
                "enabled": True}
    except Exception as exc:  # noqa: BLE001
        return {"backend": "db", "available": False, "index": index, "docs": 0,
                "enabled": True, "error": str(exc)[:160]}
