"""统一错误模型：业务异常带错误码，框架异常统一转成同构 JSON。

响应体固定为 {code, message}，前端只需按 code 分支处理；
HTTPException 会被包成 HTTP_<status> 形式的 code，保持契约一致。
"""
# ══════════════════════════════════════════════════════════════════
# 异常处理与统一错误响应
# (6) 所有业务异常都继承 AppError，由全局 handler 统一转成 {code, message}；
#     参数校验错误由 main.py 的 validation_error_handler 翻译成中文；
#     HTTPException 包装成 HTTP_<status>，保证前端只维护一套解析逻辑。
# ══════════════════════════════════════════════════════════════════
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


class AppError(Exception):
    # 业务异常基类，code 给前端分支，status_code 决定 HTTP 状态码
    """业务异常：携带错误码与 HTTP 状态码，统一转换为 JSON。"""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class NotFoundError(AppError):
    """资源不存在（404）。"""
    def __init__(self, message: str = "资源不存在") -> None:
        super().__init__("NOT_FOUND", message, 404)


class ConflictError(AppError):
    """状态冲突，如重复创建、版本不匹配（409）。"""
    def __init__(self, message: str) -> None:
        super().__init__("CONFLICT", message, 409)


class ValidationError(AppError):
    """业务参数校验失败（422），与 pydantic 的请求体校验区分开。"""
    def __init__(self, message: str) -> None:
        super().__init__("VALIDATION_ERROR", message, 422)


class UnauthorizedError(AppError):
    """未登录或令牌失效（401）。"""
    def __init__(self, message: str = "缺少或非法的访问令牌") -> None:
        super().__init__("UNAUTHORIZED", message, 401)


class ForbiddenError(AppError):
    """已登录但无权限（403）。"""
    def __init__(self, message: str = "无权访问该资源") -> None:
        super().__init__("FORBIDDEN", message, 403)


class TooManyRequestsError(AppError):
    """触发限流或账号锁定（429）。"""
    def __init__(self, message: str = "请求过于频繁，请稍后再试") -> None:
        super().__init__("RATE_LIMITED", message, 429)


async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    """把业务异常映射为 {code, message}，状态码取自异常自身。"""
    # 所有 AppError 子类都走这个统一出口
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
    """包装框架 HTTPException，保持与业务异常一致的响应结构。"""
    # 框架层 404/405 等异常也包装成同构 JSON
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": f"HTTP_{exc.status_code}", "message": exc.detail},
    )
