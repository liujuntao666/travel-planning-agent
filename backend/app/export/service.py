"""行程导出：把当前激活版本渲染成 PDF / 长图 / 公众号 HTML，并落一条导出记录。

为什么产物是「文件」而非接口流式返回：导出文件体积大、需要断点续传与缓存，生产环境由
Caddy/nginx 直接从共享卷读取 /static 下的文件，不占用 Python worker；这里只负责生成文件、
登记元数据，file_url 指向静态路径，需与反向代理的静态目录约定保持一致。
隐含约束：
- 渲染前必须取 current_version 再 serialize，保证导出内容与用户当前看到的一致。
- 生成用 try/except 包住，失败只把记录置为 3（失败）并写 fail_reason，不向上抛，
  避免一次导出失败拖垮整个请求。
- 中文字体依赖运行环境，长图渲染缺字体时直接报 EXPORT_FONT_MISSING。
"""
# ══════════════════════════════════════════════════════════════════
# 本地文件存储与访问适配
# (13) 导出目录和静态访问前缀来自 config；导出文件写入 export_dir；
#      file_url 优先走 CDN，未配置时回退 /static；
#      字体按 Windows/Linux 候选路径探测；生成失败只记状态，不向上抛异常。
# ══════════════════════════════════════════════════════════════════
import hashlib
import hmac
import html
import math
import time
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.errors import AppError
from app.common.logging import get_logger
from app.itinerary.service import current_version, serialize_trip
from app.models import Trip, TripExport

log = get_logger(__name__)

# 下载令牌有效期：列表接口每次都会重新签发，10 分钟足够用户点开链接
DOWNLOAD_TOKEN_TTL_S = 600

# 格式到扩展名的映射，同时充当「支持格式」白名单
FORMAT_EXT = {"PDF": "pdf", "LONG_IMAGE": "png", "WECHAT_ARTICLE": "html"}
# 格式到中文展示名，供列表接口 format_label 使用
FORMAT_LABEL = {"PDF": "PDF 行程单", "LONG_IMAGE": "长图", "WECHAT_ARTICLE": "微信长文"}
# 下载接口的媒体类型：浏览器据此直接预览或下载
FORMAT_MIME = {"PDF": "application/pdf", "LONG_IMAGE": "image/png", "WECHAT_ARTICLE": "text/html"}


def _sign(export_id: int, expires_at: int) -> str:
    """对「导出 id + 过期时间」做 HMAC 签名，令牌不落库也能校验。"""
    raw = f"{export_id}:{expires_at}".encode("utf-8")
    return hmac.new(settings.auth_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()[:32]


def download_token(export_id: int, ttl_s: int = DOWNLOAD_TOKEN_TTL_S) -> str:
    """签发短时下载令牌，格式 id.exp.signature，可直接拼进 URL。"""
    expires_at = int(time.time()) + ttl_s
    return f"{export_id}.{expires_at}.{_sign(export_id, expires_at)}"


def verify_download_token(token: str) -> int:
    """校验下载令牌并返回导出 id；伪造、过期、格式错误统一按链接失效处理。"""
    try:
        raw_id, raw_exp, signature = token.split(".")
        export_id, expires_at = int(raw_id), int(raw_exp)
    except (ValueError, AttributeError) as exc:
        raise AppError("EXPORT_LINK_INVALID", "下载链接无效", 404) from exc
    if expires_at <= int(time.time()):
        raise AppError("EXPORT_LINK_EXPIRED", "下载链接已过期，请重新获取", 404)
    if not hmac.compare_digest(signature, _sign(export_id, expires_at)):
        raise AppError("EXPORT_LINK_INVALID", "下载链接无效", 404)
    return export_id


def download_url(export_id: int) -> str:
    """拼出前端可直接打开的短时下载地址（同源 API，不依赖 /static 公开挂载）。"""
    return f"{settings.api_prefix}/exports/download?token={download_token(export_id)}"


def _esc(value) -> str:
    """HTML 转义并吞掉 None；所有拼进 HTML 的动态值都必须过它，防止 XSS。"""
    return html.escape(str(value or ""))


def _degrade_count(plan: dict) -> int:
    """统计行程里「待确认/降级」信息总数，写入导出记录用于提示数据可信度。

    三处来源各自独立计数：plan 级 degrade_notes、逐日条目与住宿的 degrade_flag、交通腿的 degrade_flag。
    """
    count = len(plan.get("degrade_notes") or [])
    # 逐日：景点/餐厅等条目 + 当天住宿各自独立计数
    for day in plan.get("days", []):
        count += sum(1 for i in day.get("items", []) if i.get("degrade_flag"))
        if (day.get("lodging") or {}).get("degrade_flag"):
            count += 1
    # 交通：每段降级的交通腿各计一次
    for leg in plan.get("transports", []):
        if leg.get("degrade_flag"):
            count += 1
    return count


def render_wechat_html(plan: dict) -> str:
    """渲染公众号内联样式 HTML；用 section + 内联 style，兼容公众号编辑器直接粘贴。"""
    trip = plan["trip"]
    budget = plan.get("budget") or {}
    parts = [
        '<section style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',sans-serif;'
        'max-width:680px;margin:0 auto;color:#2b2b2b;line-height:1.7;">',
        f'<h1 style="font-size:22px;margin:0 0 6px;">{_esc(trip["title"])}</h1>',
        f'<p style="color:#8a8f98;font-size:13px;margin:0 0 16px;">'
        f'{_esc(trip["origin_city"])} 出发 · {_esc(trip["dest_cities"])} · '
        f'{trip["day_count"]} 天 {trip["night_count"]} 晚 · {trip["people_count"]} 人 · {_esc(trip.get("style_name"))}</p>',
        f'<p style="background:#f6f8fa;border-radius:8px;padding:12px;font-size:14px;">'
        f'预算合计约 <b style="color:#e67700;">{budget.get("total", 0):.0f} 元</b>'
        f'（交通 {budget.get("transport", 0):.0f} / 住宿 {budget.get("lodging", 0):.0f} / '
        f'门票 {budget.get("tickets", 0):.0f} / 餐饮 {budget.get("meals", 0):.0f}）</p>',
    ]
    # 有降级信息时在顶部显著提示，避免用户误信未确认的价格/班次
    if plan.get("degrade_notes"):
        parts.append(
            '<p style="font-size:13px;color:#b26a00;background:#fff8e6;border-radius:8px;padding:10px;">'
            "以下信息待确认：" + "；".join(_esc(n) for n in plan["degrade_notes"]) + "</p>"
        )
    # 逐日渲染：天气 → 条目 → 住宿
    for day in plan.get("days", []):
        parts.append(f'<h2 style="font-size:17px;margin:22px 0 8px;border-left:4px solid #3b82f6;padding-left:8px;">'
                     f'Day {day["day_index"]} · {_esc(day.get("city"))} · {_esc(day.get("theme"))}</h2>')
        weather = day.get("weather")
        if weather:
            parts.append(f'<p style="font-size:13px;color:#6b7280;margin:0 0 8px;">'
                         f'{_esc(weather.get("weather_text"))} {weather.get("temp_min")}~{weather.get("temp_max")}℃'
                         f'　{_esc(weather.get("dressing_tip"))}</p>')
        for item in day.get("items", []):
            flag = "（信息待确认）" if item.get("degrade_flag") else ""
            parts.append(
                f'<p style="margin:6px 0;font-size:14px;">'
                f'<span style="color:#3b82f6;font-weight:600;">{_esc((item.get("start_time") or "")[:5])}</span> '
                f'{_esc(item.get("ref_name"))}{flag}'
                f'<span style="color:#8a8f98;font-size:13px;">　{_esc(item.get("note"))}</span></p>'
            )
        lodging = day.get("lodging")
        if lodging:
            flag = "（信息待确认）" if lodging.get("degrade_flag") else ""
            parts.append(f'<p style="font-size:13px;color:#6b7280;margin:8px 0 0;">'
                         f'住宿：{_esc(lodging.get("hotel_name"))}{flag} · {_esc(lodging.get("room_type"))} · '
                         f'{lodging.get("price_per_night", 0):.0f} 元/晚</p>')
    parts.append('<p style="font-size:12px;color:#9ca3af;margin-top:24px;">'
                 '本行程单由旅游规划智能体生成，价格与班次均来自实时工具返回，请出行前再次确认。</p>')
    parts.append("</section>")
    return "\n".join(parts)


def render_pdf(plan: dict, path: Path) -> int:
    """渲染 PDF 行程单，返回估算页数；用内置 STSong-Light 中文字体，免装字体文件。

    页数按「总条目数 / 28」粗估，仅用于列表展示，不是精确排版页数。
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    # 使用 reportlab 内置的 CID 中文字体，避免依赖外部字体文件
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    title_style = ParagraphStyle("title", fontName="STSong-Light", fontSize=20, leading=28, spaceAfter=6)
    h2 = ParagraphStyle("h2", fontName="STSong-Light", fontSize=13, leading=20, spaceBefore=12, spaceAfter=6)
    body = ParagraphStyle("body", fontName="STSong-Light", fontSize=9.5, leading=14)
    small = ParagraphStyle("small", fontName="STSong-Light", fontSize=8, leading=12, textColor=colors.grey)

    trip = plan["trip"]
    budget = plan.get("budget") or {}
    story = [
        Paragraph(_esc(trip["title"]), title_style),
        Paragraph(
            f'{_esc(trip["origin_city"])} 出发 · {_esc(trip["dest_cities"])} · '
            f'{trip["day_count"]} 天 {trip["night_count"]} 晚 · {trip["people_count"]} 人 · '
            f'{_esc(trip.get("style_name"))}', small),
        Spacer(1, 6),
        Paragraph(
            f'合计约 {budget.get("total", 0):.0f} 元（交通 {budget.get("transport", 0):.0f} / '
            f'住宿 {budget.get("lodging", 0):.0f} / 门票 {budget.get("tickets", 0):.0f} / '
            f'餐饮 {budget.get("meals", 0):.0f}）', body),
    ]
    if plan.get("degrade_notes"):
        story.append(Paragraph("待确认：" + "；".join(_esc(n) for n in plan["degrade_notes"]), small))

    # 每天一张三列表格：时间/安排/说明，表头随分页重复
    for day in plan.get("days", []):
        story.append(Paragraph(
            f'Day {day["day_index"]} · {_esc(day.get("city"))} · {_esc(day.get("theme"))}', h2))
        if day.get("weather"):
            w = day["weather"]
            story.append(Paragraph(
                f'{_esc(w.get("weather_text"))} {w.get("temp_min")}~{w.get("temp_max")}℃ '
                f'{_esc(w.get("dressing_tip"))}', small))
        rows = [[Paragraph("时间", body), Paragraph("安排", body), Paragraph("说明", body)]]
        for item in day.get("items", []):
            flag = "（待确认）" if item.get("degrade_flag") else ""
            rows.append([
                Paragraph(_esc((item.get("start_time") or "")[:5]), body),
                Paragraph(_esc(item.get("ref_name")) + flag, body),
                Paragraph(_esc(item.get("note")), body),
            ])
        table = Table(rows, colWidths=[20 * mm, 55 * mm, 95 * mm], repeatRows=1)
        table.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), "STSong-Light"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef4ff")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d8dee9")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(table)
        lodging = day.get("lodging")
        if lodging:
            story.append(Paragraph(
                f'住宿：{_esc(lodging.get("hotel_name"))} · {_esc(lodging.get("room_type"))} · '
                f'{lodging.get("price_per_night", 0):.0f} 元/晚', small))
        story.append(Spacer(1, 4))

    story.append(Paragraph(
        "本行程单由旅游规划智能体生成，价格、班次、房态均来自工具实时返回；标注「待确认」的信息请在出行前核实。", small))
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=trip["title"], author="Travel Planning Agent")
    doc.build(story)
    # 页数粗估：每页约 28 条，最少 1 页
    return max(1, math.ceil(sum(len(d.get("items", [])) for d in plan["days"]) / 28))


def _font_path() -> str | None:
    """按优先级探测系统中文字体，返回第一个存在的路径；都没有则返回 None 交由调用方报错。

    跨平台候选：Windows 用微软雅黑/黑体，Linux 用 Noto CJK / 文泉驿，最后兜底 DejaVu。
    """
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    return None


def render_long_image(plan: dict, path: Path) -> int:
    """渲染一张竖向长图，返回估算页数；先按字体宽度逐字换行，再按累计高度建画布。

    关键约束：必须先把所有文字换行后的总高度量出来才能创建画布（Pillow 不支持动态扩展），
    因此分两趟：先 wrap 计算行与行高，再统一绘制。
    """
    from PIL import Image, ImageDraw, ImageFont

    font_path = _font_path()
    if not font_path:
        raise AppError("EXPORT_FONT_MISSING", "缺少中文字体，无法生成长图", 500)
    # 画布宽度固定 1080px，贴近公众号/朋友圈长图的阅读习惯
    width, margin = 1080, 60
    try:
        title_font = ImageFont.truetype(font_path, 46)
        head_font = ImageFont.truetype(font_path, 34)
        body_font = ImageFont.truetype(font_path, 26)
        small_font = ImageFont.truetype(font_path, 22)
    except OSError as exc:
        raise AppError("EXPORT_FONT_MISSING", f"字体加载失败：{exc}", 500) from exc

    trip = plan["trip"]
    budget = plan.get("budget") or {}
    lines: list[tuple[str, object, str]] = []
    lines.append((trip["title"], title_font, "#111827"))
    lines.append((f'{trip["origin_city"]} 出发 · {trip["dest_cities"]} · {trip["day_count"]} 天 '
                  f'{trip["night_count"]} 晚 · {trip["people_count"]} 人', small_font, "#6b7280"))
    lines.append((f'合计约 {budget.get("total", 0):.0f} 元', body_font, "#e67700"))
    for note in plan.get("degrade_notes") or []:
        lines.append((f"待确认：{note}", small_font, "#b26a00"))
    for day in plan.get("days", []):
        lines.append((f'Day {day["day_index"]} · {day.get("city")} · {day.get("theme")}', head_font, "#1d4ed8"))
        for item in day.get("items", []):
            flag = "（待确认）" if item.get("degrade_flag") else ""
            text = f'{(item.get("start_time") or "")[:5]}　{item.get("ref_name")}{flag}'
            lines.append((text, body_font, "#111827"))
            if item.get("note"):
                lines.append((f'　　{item.get("note")}', small_font, "#6b7280"))
        if day.get("lodging"):
            lod = day["lodging"]
            lines.append((f'住宿：{lod.get("hotel_name")} · {lod.get("room_type")} · '
                          f'{lod.get("price_per_night", 0):.0f} 元/晚', small_font, "#374151"))

    # 逐字累加测宽，超过可用宽度就换行；中文字体近似等宽，效果足够
    def wrap(text: str, font, max_width: int) -> list[str]:
        result, current = [], ""
        for ch in text:
            if font.getlength(current + ch) <= max_width:
                current += ch
            else:
                result.append(current)
                current = ch
        if current:
            result.append(current)
        return result or [""]

    # 第一趟：把每条文字按宽度切成多行，并记录行高
    rendered: list[tuple[str, object, str, int]] = []
    for text, font, color in lines:
        for segment in wrap(text, font, width - margin * 2):
            rendered.append((segment, font, color, int(font.size * 1.75)))
    # 第二趟：先按总高度创建画布，再统一绘制
    height = margin * 2 + sum(line[3] for line in rendered)
    image = Image.new("RGB", (width, max(height, 600)), "#ffffff")
    draw = ImageDraw.Draw(image)
    y = margin
    for text, font, color, line_height in rendered:
        draw.text((margin, y), text, font=font, fill=color)
        y += line_height
    image.save(str(path), "PNG", optimize=True)
    # 页数粗估：每 1600px 视作一页
    return max(1, math.ceil(height / 1600))


def generate_export(db: Session, trip: Trip, fmt: str) -> TripExport:
    """生成导出文件并登记 TripExport 记录；无论成功失败都返回记录，不向上抛异常。

    步骤：校验格式 → 取当前版本快照 → 生成唯一文件名 → 按格式渲染 → 回填 file_url/大小/页数。
    status 约定：1=处理中、2=成功、3=失败；成功后把 trip.status 抬到至少 4（已导出）。
    """
    if fmt not in FORMAT_EXT:
        raise AppError("EXPORT_FORMAT", "仅支持 PDF / LONG_IMAGE / WECHAT_ARTICLE", 422)
    # 固定取当前激活版本，保证导出内容与用户所见一致
    version = current_version(db, trip)
    plan = serialize_trip(db, trip, version)
    # 文件名 = EXP + 时间戳 + 4 位序号 + 12 位随机串：按时间可排序，且随机部分足够长，
    # 即使通过 /static 公开目录访问也无法靠枚举猜到；正式下载仍走带签名的 /exports/download
    export_no = f"EXP{datetime.now():%Y%m%d%H%M%S}{uuid.uuid4().hex[:4].upper()}"
    # 路径不写死，统一从 settings.export_dir 取，换环境只改配置或挂卷
    # 确保导出目录存在；file_url 走静态挂载，由反向代理直接读取
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    path = settings.export_dir / f"{export_no}-{uuid.uuid4().hex[:12]}.{FORMAT_EXT[fmt]}"
    record = TripExport(
        export_no=export_no,
        trip_id=trip.id,
        trip_version_id=version.id,
        format=fmt,
        degrade_notice_count=_degrade_count(plan),
        status=1,
    )
    # 先落「处理中」记录并 flush 拿到 id，再渲染，失败也能留下痕迹
    db.add(record)
    db.flush()
    try:
        if fmt == "PDF":
            pages = render_pdf(plan, path)
        elif fmt == "LONG_IMAGE":
            pages = render_long_image(plan, path)
        else:
            path.write_text(
                "<!doctype html><html><head><meta charset='utf-8'>"
                f"<title>{_esc(plan['trip']['title'])}</title></head><body style='background:#fff;padding:16px'>"
                + render_wechat_html(plan) + "</body></html>",
                encoding="utf-8",
            )
            pages = 1
        # 优先走 CDN（源站回源或 OSS 源站都可），未配置时回退到同源 static_mount
        # 配置了 EXPORT_CDN_URL 就返回 CDN 地址，否则走同源 /static
        if getattr(settings, "export_cdn_url", ""):
            record.file_url = f"{settings.export_cdn_url.rstrip('/')}/{path.name}"
        else:
            record.file_url = f"{settings.static_mount}/{path.name}"
        record.file_size = path.stat().st_size
        record.page_count = pages
        record.status = 2
        # 行程至少推进到「已导出」状态，但不回退更靠后的状态
        trip.status = max(trip.status or 2, 4)
    except Exception as exc:
        log.exception("export failed")
        # 失败只记录原因，不向上抛，避免一次导出失败影响整个请求
        record.status = 3
        record.fail_reason = str(exc)[:250]
    db.flush()
    return record


def list_exports(db: Session, trip: Trip, include_expired: bool = False) -> list[dict]:
    """列出某行程的导出记录，按 id 倒序。

    默认只返回有效记录（文件未被清理），include_expired=True 时展示全部历史；
    expired 字段供前端区分「文件仍可下载」与「文件已过期」。
    """
    stmt = select(TripExport).where(TripExport.trip_id == trip.id, TripExport.deleted == 0)
    if not include_expired:
        stmt = stmt.where(TripExport.expired_flag == 0)
    rows = db.scalars(stmt.order_by(TripExport.id.desc())).all()
    return [
        {
            "id": r.id,
            "export_no": r.export_no,
            "format": r.format,
            "format_label": FORMAT_LABEL.get(r.format, r.format),
            "file_url": r.file_url,
            "download_url": download_url(r.id) if not r.expired_flag else None,
            "file_size": r.file_size,
            "page_count": r.page_count,
            "degrade_notice_count": r.degrade_notice_count,
            "status": r.status,
            "fail_reason": r.fail_reason,
            "expired": bool(r.expired_flag),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
