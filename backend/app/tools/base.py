# 工具层的数据契约：定义一次外部查询的入参、单工具结果、以及汇总后的结果包。
# 位于对话链路与行程引擎之间：gateway 产出 ToolBundle，engine 只通过 data()/degraded_types 读取。
# 关键不变量：任何工具失败都要以 ToolResult 形式存在（degrade=True），不允许缺键，
# 这样引擎无需判空即可按统一规则降级为「信息待确认」。
from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass
class ToolRequest:
    """五类工具共享的查询入参；字段取自 PlanInput，保持「一次行程一次查询」的粒度。"""
    origin: str
    dest_cities: list[str]
    day_count: int
    people: int
    transport_mode: str | None = None
    start_date: date | None = None
    taboos: list[str] = field(default_factory=list)


@dataclass
class ToolResult:
    """单个工具的调用结果；degrade=True 表示已降级，data 可能为空或部分缺失。

    status 与 degrade 是两套语义：status 记录调用过程（SUCCESS/FAIL/TIMEOUT），
    degrade 记录数据可用性，二者组合可区分「调用成功但无数据」与「调用失败」。
    """
    tool_type: str
    status: str = "SUCCESS"
    degrade: bool = False
    data: dict | list | None = None
    result_count: int = 0
    data_source: str | None = None
    query_time: datetime | None = None
    error_code: str | None = None
    error_msg: str | None = None
    call_id: str = ""
    cost_ms: int = 0
    request_params: dict = field(default_factory=dict)


@dataclass
class ToolBundle:
    """一次行程所需的全部工具结果，按工具类型索引；trace_id 用于把五个调用串成一条链路。"""
    trace_id: str
    results: dict[str, ToolResult]

    def data(self, key: str, default=None):
        """取某工具的业务数据；工具缺失或 data 为 None 时返回 default，调用方无需判空。"""
        result = self.results.get(key)
        return result.data if result and result.data is not None else default

    @property
    def degraded_types(self) -> list[str]:
        """列出所有已降级的工具类型，写入 plan.degraded_tools 供前端提示与统计。"""
        return [r.tool_type for r in self.results.values() if r.degrade]

    @property
    def calls(self) -> list[dict]:
        """精简后的调用明细，随行程一起返回，作为「数据来源可追溯」的凭证。"""
        return [
            {
                "call_id": r.call_id,
                "tool_type": r.tool_type,
                "status": r.status,
                "degrade": r.degrade,
                "result_count": r.result_count,
                "cost_ms": r.cost_ms,
                "data_source": r.data_source,
                "error_msg": r.error_msg,
            }
            for r in self.results.values()
        ]
