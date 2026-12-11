"""PDF отчета бесплатного аудита (reportlab, шрифт DejaVu Sans лежит в репозитории: у сервера шрифтов нет).

Закрытый отчет: три проверки, итоги и пометка, что остальное открывается после заявки. Открытый: все проверки
с пояснением и советом. Тексты из пробы экранируются: PDF строится из разметки Paragraph, а адрес сайта вводит посетитель.
"""
import io
import pathlib
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

FONTS = pathlib.Path(__file__).parent / "assets" / "fonts"
LABELS = {"ok": "В порядке", "problem": "Проблема", "no_data": "Нет данных"}
COLORS = {"ok": "#1a7f4b", "problem": "#b42318", "no_data": "#555555"}
SITE = {"ok": None,
        "bad_response": "Главная ответила ошибкой: часть проверок выполнить не удалось.",
        "bot_check": "Сайт закрыт проверкой от ботов: часть проверок выполнить не удалось.",
        "unavailable": "Сайт не открылся при проверке: по большинству пунктов данных нет."}
_registered = False


def _fonts():
    global _registered
    if not _registered:
        pdfmetrics.registerFont(TTFont("Echo", str(FONTS / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("Echo-Bold", str(FONTS / "DejaVuSans-Bold.ttf")))
        pdfmetrics.registerFontFamily("Echo", normal="Echo", bold="Echo-Bold", italic="Echo", boldItalic="Echo-Bold")
        _registered = True


def _t(value) -> str:
    return escape(str(value if value is not None else ""))


def render(host: str, checked_at: str | None, site_status: str | None, data: dict, full: bool) -> bytes:
    """data: audit_checks.preview(...) или audit_checks.full(...). Возвращает байты PDF."""
    _fonts()
    h1 = ParagraphStyle("h1", fontName="Echo-Bold", fontSize=18, leading=22, spaceAfter=4)
    meta = ParagraphStyle("meta", fontName="Echo", fontSize=9, leading=12, textColor=colors.HexColor("#555555"))
    body = ParagraphStyle("body", fontName="Echo", fontSize=10, leading=14)
    title = ParagraphStyle("title", fontName="Echo-Bold", fontSize=11.5, leading=15, spaceBefore=10)
    small = ParagraphStyle("small", parent=body, fontSize=9, leading=12, textColor=colors.HexColor("#333333"))
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title="Аудит сайта %s" % host, author="Echo AI")
    t = data["totals"]
    story = [Paragraph("Аудит сайта %s" % _t(host), h1),
             Paragraph("Дата проверки: %s (UTC). Проверка одной страницы и служебных файлов сайта, один запрос с сервера "
                       "Echo AI." % _t(checked_at or "нет данных"), meta), Spacer(1, 6 * mm)]
    summary = "Проверок: %d. В порядке: %d. Проблем: %d. Нет данных: %d." % (t["checks"], t["ok"], t["problems"], t["no_data"])
    story.append(Paragraph(_t(summary), body))
    if SITE.get(site_status):
        story.append(Paragraph(_t(SITE[site_status]), body))
    for c in data["checks"]:
        story.append(Paragraph("%s: <font color='%s'>%s</font>" % (_t(c["title"]), COLORS[c["status"]], LABELS[c["status"]]), title))
        story.append(Paragraph(_t(c["summary"]), body))
        if full:
            if c.get("detail"):
                story.append(Paragraph(_t(c["detail"]), small))
            if c.get("fix"):
                story.append(Paragraph("<b>Что исправить:</b> %s" % _t(c["fix"]), small))
    if not full and t["hidden"]:
        story += [Spacer(1, 6 * mm),
                  Paragraph("Остальные проверки (%d) с пояснениями и советами, что исправить, открываются в полном отчете: "
                            "оставьте контакт на echo-ai.tech." % t["hidden"], body)]
    story += [Spacer(1, 8 * mm),
              Paragraph("Отчет показывает только то, что проверка увидела на момент даты выше. Он не обещает позиций в "
                        "поиске, трафика или попадания в ответы нейросетей. Echo AI, echo-ai.tech.", meta)]
    doc.build(story)
    return out.getvalue()
