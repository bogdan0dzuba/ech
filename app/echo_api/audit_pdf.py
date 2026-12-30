"""PDF отчета бесплатного аудита (reportlab, шрифт DejaVu Sans лежит в репозитории: у сервера шрифтов нет).

Закрытый отчет: три проверки, вывод о публикациях, итоги и пометка, что остальное открывается после заявки. Полный отчет о
сайте, который открылся, собирает audit_visitor_pdf; здесь остается полный отчет о сайте с ошибкой или защитой от роботов. Тексты из пробы экранируются: PDF строится из разметки Paragraph, а адрес сайта вводит посетитель.
"""
import io
import pathlib
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from echo_api import audit_activity, audit_publications, audit_visitor_pdf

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


def _when(checked_at: str | None) -> str:
    """2026-12-29T21:17:00Z -> 30.12.2026, 00:17 по Москве."""
    if not checked_at:
        return "нет данных"
    return datetime.fromisoformat(checked_at).astimezone(audit_activity.MSK).strftime("%d.%m.%Y, %H:%M по Москве")


SEV = {"error": "ошибка", "warning": "предупреждение", "info": "справка"}


def render(host: str, checked_at: str | None, site_status: str | None, data: dict, full: bool,
           summary: dict | None = None, pages: dict | None = None, activity: dict | None = None) -> bytes:
    """data: audit_checks.preview(...) или audit_checks.full(...); summary и pages: сводка и страницы контракта v2 (их
    видимость уже решена вызывающим: открытая часть без адресов страниц и советов); activity: публикации компании
    (audit_activity), в открытой части виден только вывод о них. Возвращает байты PDF."""
    if full and site_status == "ok" and summary:
        return audit_visitor_pdf.render(host, checked_at, data, summary, pages, activity)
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
             Paragraph("Дата проверки: %s." % _t(_when(checked_at)), meta), Spacer(1, 6 * mm)]
    totals_line = "Проверок: %d. В порядке: %d. Проблем: %d. Нет данных: %d." % (t["checks"], t["ok"], t["problems"], t["no_data"])
    story.append(Paragraph(_t(totals_line), body))
    if SITE.get(site_status):
        story.append(Paragraph(_t(SITE[site_status]), body))
    if summary:
        sc = summary.get("scores") or {}
        for label, key in (("Оценка SEO", "seo"), ("Готовность к нейросетям (GEO)", "geo")):
            value = (sc.get(key) or {}).get("value")
            story.append(Paragraph("%s: %s" % (label, "%d из 100" % value if isinstance(value, int) else "нет данных"), title))
            for line in (sc.get(key) or {}).get("explain") or []:
                story.append(Paragraph(_t(line), small))
        ct = summary.get("counts") or {}
        story.append(Paragraph(_t("Ошибок: %s, предупреждений: %s. %s." % (ct.get("errors", "нет данных"), ct.get("warnings", "нет данных"),
                                                                           summary.get("note") or "")), small))
    said = audit_publications.brief(activity, full)
    if said:
        story += [Paragraph(_t("Публикации: %s" % said["title"][:1].lower() + said["title"][1:]), title), Paragraph(_t(said["text"]), body)]
    for c in data["checks"]:
        story.append(Paragraph("%s: <font color='%s'>%s</font>" % (_t(c["title"]), COLORS[c["status"]], LABELS[c["status"]]), title))
        story.append(Paragraph(_t(c["summary"]), body))
        if full:
            if c.get("detail"):
                story.append(Paragraph(_t(c["detail"]), small))
            if c.get("fix"):
                story.append(Paragraph("<b>Что исправить:</b> %s" % _t(c["fix"]), small))
    if pages:
        story.append(Paragraph("Страницы сайта", title))
        if pages.get("checked"):
            scope = "первые %d из %d" % (pages["checked"], pages["total"]) if pages.get("scope") == "first_10" else \
                "%d из %d найденных" % (pages["checked"], pages["total"])
            story.append(Paragraph(_t("Проверено страниц: %s." % scope), body))
            if pages.get("partial"):
                story.append(Paragraph("Обход остановлен раньше, чем закончились страницы (время, ограничения сайта или ошибки): "
                                       "остальные страницы не проверялись.", small))
            if not pages.get("issues"):
                story.append(Paragraph("Проблем на проверенных страницах не найдено.", body))
        else:
            story.append(Paragraph(_t("Нет данных: %s." % (pages.get("reason") or "страницы проверить не удалось")), body))
        for i in pages.get("issues") or []:
            story.append(Paragraph("%s (%s): %d стр." % (_t(i["title"]), SEV.get(i["severity"], ""), i["count"]), body))
            if full and i.get("pages"):
                story.append(Paragraph(_t("; ".join(i["pages"][:10]) + (" и еще %d" % (i["count"] - 10) if i["count"] > 10 else "")), small))
            if full and i.get("fix"):
                story.append(Paragraph("<b>Что исправить:</b> %s" % _t(i["fix"]), small))
    if not full and t["hidden"]:
        story += [Spacer(1, 6 * mm),
                  Paragraph("Остальные проверки (%d) с пояснениями и советами, что исправить, открываются в полном отчете: "
                            "оставьте контакт на echo-ai.tech." % t["hidden"], body)]
    story += [Spacer(1, 8 * mm),
              Paragraph("Отчет показывает только то, что проверка увидела на момент даты выше. Он не обещает позиций в "
                        "поиске, трафика или попадания в ответы нейросетей. Echo AI, echo-ai.tech.", meta)]
    doc.build(story)
    return out.getvalue()


def letter(title: str, intro: str, parts: list[tuple[str, list[str], str | None]], outro: str) -> bytes:
    """Письмо клиенту: заголовок, части (название, строки, цитата) и концовка. Часть не рвется между страницами."""
    _fonts()
    h1 = ParagraphStyle("h1", fontName="Echo-Bold", fontSize=17, leading=23, spaceAfter=4)
    h2 = ParagraphStyle("h2", fontName="Echo-Bold", fontSize=13, leading=18, spaceBefore=12, spaceAfter=3)
    body = ParagraphStyle("body", fontName="Echo", fontSize=11, leading=16, spaceAfter=3, splitLongWords=1)
    quote = ParagraphStyle("quote", parent=body, leftIndent=10, textColor=colors.HexColor("#555555"))
    story = [Paragraph(_t(title), h1), Paragraph(_t(intro), body)]
    for name, lines, cited in parts:
        story.append(KeepTogether([Paragraph(_t(name), h2), *(Paragraph(_t(x), body) for x in lines),
                                   *([Paragraph(_t(cited), quote)] if cited else [])]))
    story += [Spacer(1, 6 * mm), Paragraph(_t(outro), body)]
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                      bottomMargin=18 * mm, title=title, author="Echo AI").build(story)
    return out.getvalue()
