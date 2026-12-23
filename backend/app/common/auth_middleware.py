"""接口拦截：统一校验 Bearer 令牌与 Redis 会话，等价于安全框架的过滤链。

只拦截 api_prefix 下的非白名单路径；OPTIONS 预检直接放行，否则浏览器预检会被 401 卡住。
校验通过后把 user_id/role 写入 request.state，供路由与日志复用。
"""
# ══════════════════════════════════════════════════════════════════
# 过滤器（鉴权中间件）
# (8) 本项目没有 Shiro/Spring Security；用 Starlette 中间件实现等价的过滤链。
#     白名单放行登录/验证码/文档，其余请求必须同时满足：
#     令牌签名有效 + Redis 会话存在 + 会话里的 user_id 与令牌 sub 一致。
#     之所以还要查 Redis 会话，是因为无状态令牌本身无法主动踢下线。
# ══════════════════════════════════════════════════════════════════
# ★ 答辩定位 · 过滤器：白名单 → 验签 → Redis 会话存在 → user_id 一致，四关全过才放行
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.common.auth_session import get_session
from app.common.config import settings
from app.common.errors import UnauthorizedError
from app.common.security import decode_token

# 精确匹配的白名单：登录注册、找回密码、健康检查与文档入口
# 注意是整串相等而非前缀匹配，新增子路径需显式登记
# 白名单是精确匹配；/public/ 前缀则按分享令牌免登录，令牌本身即凭证
WHITELIST = {
    "/health",
    "/",
    "/docs",
    "/openapi.json",
    "/redoc",
    f"{settings.api_prefix}/auth/captcha",
    f"{settings.api_prefix}/auth/register",
    f"{settings.api_prefix}/auth/login",
    f"{settings.api_prefix}/auth/password/forgot",
    f"{settings.api_prefix}/auth/password/reset",
    f"{settings.api_prefix}/users/login",
    # 导出下载用短时签名令牌自证身份，URL 本身即凭证，不需要再登录
    f"{settings.api_prefix}/exports/download",
}


class AuthMiddleware(BaseHTTPMiddleware):
    """全局鉴权中间件：在进入路由前完成令牌与会话校验，失败直接短路返回 401。"""
    # 进入路由前先过这层过滤器，失败直接 401，不进入业务代码
    async def dispatch(self, request, call_next):
        """对受保护路径做令牌+会话双校验，未通过直接返回 401 而不进入路由。"""
        path = request.url.path
        # OPTIONS 是跨域预检、非 API 路径（静态资源/文档）不参与鉴权
        if request.method == "OPTIONS" or not path.startswith(settings.api_prefix):
            return await call_next(request)
        if path in WHITELIST:
            # 白名单路径免鉴权，登录、验证码、文档都靠它放行
            return await call_next(request)
        # 公开分享页按令牌访问，整段前缀免登录；令牌本身即访问凭证
        if path.startswith(f"{settings.api_prefix}/public/"):
            return await call_next(request)

        authorization = request.headers.get("Authorization", "")
        # 没带 Bearer 头直接拒，业务代码根本不会执行
        if not authorization.startswith("Bearer "):
            return _unauthorized("缺少访问令牌")
        token = authorization[7:].strip()
        try:
            payload = decode_token(token)
        except UnauthorizedError as exc:
            return _unauthorized(exc.message)
        # 令牌签名有效不代表仍在线：会话被吊销后必须立即失效
        session = get_session(token)
        if not session or int(session.get("user_id", 0)) != int(payload.get("sub", 0)):
            return _unauthorized("登录会话已失效，请重新登录")
        request.state.user_id = int(payload.get("sub", 0))
        request.state.role = payload.get("role")
        return await call_next(request)


# 拼一个和业务异常同构的 401 响应体，前端统一处理
def _unauthorized(message: str) -> JSONResponse:
    """与业务异常保持同构的 401 响应，便于前端统一处理。"""
    return JSONResponse(status_code=401, content={"code": "UNAUTHORIZED", "message": message})
