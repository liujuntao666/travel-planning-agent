# 工具网关：行程生成前的并发取数层，向上只暴露 collect() 一个入口。
# 输入是 ToolRequest 与追踪信息，输出 ToolBundle；五类工具各自独立执行、独立降级。
# 关键不变量：无论单个工具失败、超时还是无数据，都必须回填一个 ToolResult，
# 且每次调用都写 ToolCallLog，保证「行程里的每个数字都能回溯到一次调用」。
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime

from app.common.config import settings
from app.common.db import SessionLocal
from app.common.logging import get_logger
from app.models import ToolCallLog
from app.tools.base import ToolBundle, ToolRequest, ToolResult
from app.tools.providers import query_food, query_hotels, query_pois, query_transport, query_weather

log = get_logger(__name__)

# 工具名到实现的静态映射；键名同时是 ToolBundle.results 的索引与引擎读取数据的 key
TASKS = {
    "POI": query_pois,
    "TRANSPORT": query_transport,
    "HOTEL": query_hotels,
    "WEATHER": query_weather,
    "FOOD": query_food,
}

# 日志摘要用的中文短语，避免把大段返回体写进 ToolCallLog
SUMMARY = {
    "POI": "返回景点",
    "TRANSPORT": "返回交通班次",
    "HOTEL": "返回住宿",
    "WEATHER": "返回逐日预报",
    "FOOD": "返回美食",
}


def _call(tool_type: str, req: ToolRequest, trace_id: str, conversation_id: int | None,
          trip_id: int | None) -> ToolResult:
    """执行单个工具并落调用日志；任何异常都收敛为 FAIL + degrade，绝不向上抛。

    使用独立 Session（SessionLocal）而非请求级 db：并发线程不能共享同一 SQLAlchemy Session，
    同时让工具日志在独立事务提交，避免与主事务互相阻塞或一起回滚。
    """
    started = time.perf_counter()
    call_id = f"TC{datetime.now():%Y%m%d%H%M%S}{tool_type[:3]}{uuid.uuid4().hex[:6].upper()}"
    # 只记录结构化入参，便于复现查询；不含用户原始文本
    params = {
        "origin": req.origin,
        "dest_cities": req.dest_cities,
        "day_count": req.day_count,
        "people": req.people,
        "start_date": req.start_date.isoformat() if req.start_date else None,
    }
    result = ToolResult(tool_type=tool_type, call_id=call_id, request_params=params)

    if settings.tool_offline:
        # 故障注入开关：跳过真实查询，直接产出降级结果，用于演示 NFR-05 的可用性兜底
        result.status = "FAIL"
        result.degrade = True
        result.error_code = "TOOL_OFFLINE"
        result.error_msg = "故障注入演练：外部服务不可用，已降级为信息待确认"
    else:
        db = SessionLocal()
        try:
            data = TASKS[tool_type](db, req)
            result.data = data
            # 结果形态有两种：列表（POI/HOTEL/FOOD）与字典（TRANSPORT 的 legs、WEATHER 的 by_city）
            # 下面分别统计条数并取首个元素推断 data_source
            if isinstance(data, list):
                result.result_count = len(data)
                result.degrade = len(data) == 0
                first = data[0] if data else None
            else:
                legs = data.get("legs", []) if isinstance(data, dict) else []
                city_weather = data.get("by_city", {}) if isinstance(data, dict) else {}
                if legs:
                    result.result_count = sum(len(leg["options"]) for leg in legs)
                    result.degrade = result.result_count == 0
                    first = next((o for leg in legs for o in leg["options"]), None)
                else:
                    result.result_count = sum(len(v) for v in city_weather.values())
                    result.degrade = result.result_count == 0
                    first = next((w for v in city_weather.values() for w in v), None)
            result.data_source = (first or {}).get("data_source") if isinstance(first, dict) else None
            result.query_time = datetime.now()
            if result.degrade:
                # 查询成功但零结果，也按降级处理：下游无法区分「确实没有」与「源数据缺失」，统一标待确认
                result.error_code = "EMPTY_RESULT"
                result.error_msg = "外部服务无可用数据，已降级为信息待确认"
        except Exception as exc:
            result.status = "FAIL"
            result.degrade = True
            result.error_code = "TOOL_ERROR"
            result.error_msg = str(exc)[:500]
            log.warning("tool %s failed: %s", tool_type, exc)
        finally:
            db.close()

    result.cost_ms = int((time.perf_counter() - started) * 1000)
    if result.status == "SUCCESS" and result.degrade:
        # status 表达「调用过程是否成功」，degrade 表达「数据是否可用」，此处保持 status 为 SUCCESS
        result.status = "SUCCESS"
    summary = (
        f"{SUMMARY[tool_type]} {result.result_count} 条"
        if not result.degrade
        else f"{SUMMARY[tool_type]}无可用数据，降级为信息待确认"
    )
    # 日志写入再开一个独立 Session，且整体 try 包裹：日志失败只告警，不能影响已经拿到的业务结果
    try:
        db = SessionLocal()
        db.add(
            ToolCallLog(
                call_id=call_id,
                trace_id=trace_id,
                conversation_id=conversation_id,
                trip_id=trip_id,
                tool_type=tool_type,
                request_params=params,
                response_summary=summary[:512],
                result_count=result.result_count,
                status=result.status,
                degrade_flag=1 if result.degrade else 0,
                cost_ms=result.cost_ms,
                error_code=result.error_code,
                error_msg=result.error_msg,
                called_at=datetime.now(),
            )
        )
        db.commit()
        db.close()
    except Exception as exc:
        log.warning("write tool log failed: %s", exc)
    return result


def collect(req: ToolRequest, trace_id: str, conversation_id: int | None = None,
            trip_id: int | None = None) -> ToolBundle:
    """五类工具并行调用，单工具超时 5 秒，超时即降级（NFR-08）。

    并发而非串行的原因：五类查询彼此无依赖，串行时延是各工具之和，并发后约为最慢一个。
    注意超时是「按 future 逐个等待」的：某个工具超时会被标记为 TIMEOUT 并继续处理其余结果，
    但被放弃的线程仍在后台运行，线程池退出时会等待其结束，因此极端情况下总耗时可能超过单次超时。
    """
    timeout_s = max(settings.tool_timeout_ms, 100) / 1000
    results: dict[str, ToolResult] = {}
    with ThreadPoolExecutor(max_workers=len(TASKS), thread_name_prefix="tool") as pool:
        futures = {
            tool: pool.submit(_call, tool, req, trace_id, conversation_id, trip_id)
            for tool in TASKS
        }
        for tool, future in futures.items():
            try:
                results[tool] = future.result(timeout=timeout_s)
            except FutureTimeout:
                # 超时也构造完整 ToolResult，保证 results 键齐全、引擎无需特判
                call_id = f"TC{datetime.now():%Y%m%d%H%M%S}{tool[:3]}TIMEOUT"
                results[tool] = ToolResult(
                    tool_type=tool,
                    status="TIMEOUT",
                    degrade=True,
                    error_code="TIMEOUT_5000",
                    error_msg=f"单工具超时 {int(timeout_s * 1000)} 毫秒，已降级",
                    call_id=call_id,
                    cost_ms=int(timeout_s * 1000),
                    request_params={},
                )
    return ToolBundle(trace_id=trace_id, results=results)
