"""PDF проверки сайта для продажи: его сотрудник отправляет потенциальному клиенту (решение 1617).

Вид задан образцом владельца от 24.12.2026: темная шапка и подвал, номер раздела, крупный вывод, серые карточки.
Отличие от audit_pdf.py (отчет посетителю): здесь сначала вывод и что исправить, потом доказательства и предложение.

Честность та же: только то, что увидела проверка, с датой и источником; чего не измеряли (позиции в поиске, ответы
нейросетей, конкуренты), то названо не измеренным, а не пропущено молча. Обещаний позиций, трафика и заявок нет.
Адрес и тексты сайта экранируются: Paragraph понимает разметку.
"""
import io
import pathlib
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote
from xml.sax.saxutils import escape

from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.enums import TA_RIGHT  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle  # type: ignore[import-untyped]
from reportlab.lib.units import mm  # type: ignore[import-untyped]
from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
from reportlab.pdfbase.ttfonts import TTFont  # type: ignore[import-untyped]
from reportlab.pdfgen.canvas import Canvas  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    BaseDocTemplate,
    Flowable,
    Frame,
    KeepTogether,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from echo_api import audit_pages

FONTS = pathlib.Path(__file__).parent / "assets" / "fonts"
DARK, BLUE, GREY = colors.HexColor("#1b1c1e"), colors.HexColor("#2b5597"), colors.HexColor("#f1f2f4")
MUTED, LINE = colors.HexColor("#63666b"), colors.HexColor("#d9dbdf")
TONE = {"ok": "#1a7f4b", "problem": "#b42318", "no_data": "#63666b", "error": "#b42318", "warning": "#a15c00",
        "info": "#63666b"}
STATUS = {"ok": "В порядке", "problem": "Исправить", "no_data": "Нет данных"}
SEVERITY = {"error": "Ошибка", "warning": "Предупреждение", "info": "Можно улучшить"}
RANK = {"error": 0, "warning": 1, "info": 2}
MARGIN, BAND, FOOT = 18 * mm, 17 * mm, 12 * mm
WIDTH = A4[0] - 2 * MARGIN
MAX_TEXT = 600
MSK = timezone(timedelta(hours=3))
VALID_DAYS = 30  # столько отчет считается актуальным и столько же отдается вместо новой проверки (sales_audit)
KEY_CHECKS = ("robots", "noindex", "response")  # без них нельзя сказать, что настройки поиску не мешают
KEY_GEO = ("geo_ai_bots", "geo_text_in_html")  # без них нельзя сказать, что нейросети прочитают сайт
MAX_URL = 120  # длинный адрес с параметрами обрезаем: пример нужен, чтобы узнать страницу
MAX_URLS = 5  # примеров адресов на одну находку: полный список есть у сотрудника
WHERE = (("Поиск", "Профессиональное SEO для Яндекса и Google"), ("Российские нейросети", "Алиса и ГигаЧат"),
         ("Мировые нейросети", "ChatGPT, Claude, Perplexity, DeepSeek"))
STEPS = (("Выбираем главное", "Вместе определяем услуги и города, которые приносят вам деньги. Этот отчет уже первая часть работы."),
         ("Составляем план", "Каких материалов не хватает и в каком порядке их готовить. Лишнее вы убираете. Правки сайта из отчета "
         "считаем отдельно и заранее."),
         ("Готовим и публикуем", "Статьи выходят на вашем сайте или его поддомене. Факты и цены только из ваших данных."),
         ("Рассказываем о них", "Подключим ваш Telegram-канал и сообщество ВКонтакте, и анонс каждой статьи уходит туда сам."),
         ("Замеряем и уточняем", "Показываем, что вышло и что изменилось в поиске, с источником у каждого числа. По этим данным уточняем план."))
ASK = ("С каких исправлений вы бы начали и почему?", "Что будет сделано за первый месяц и как мы увидим результат?",
       "Можно ли проверить, советуют ли нас нейросети?", "Сколько это стоит и что нужно от нас?")
CASE = (("1 → 32", "Страниц в поиске Яндекса", "07.10 и 02.12.2026, Яндекс Вебмастер"),  # те же числа, что в кейсе на сайте (site/lib/home.mjs)
        ("2 806 → 4 109", "Показов в Google за 28 дней", "Рост 46 %, 05.11-02.12.2026, Search Console"))
OURS = ("План материалов", "Как мы поможем", "Следующий шаг")
_registered = False


def _fonts():
    global _registered
    if not _registered:
        pdfmetrics.registerFont(TTFont("Sales", str(FONTS / "Carlito-Regular.ttf")))
        pdfmetrics.registerFont(TTFont("Sales-Bold", str(FONTS / "Carlito-Bold.ttf")))
        pdfmetrics.registerFontFamily("Sales", normal="Sales", bold="Sales-Bold", italic="Sales", boldItalic="Sales-Bold")
        _registered = True


def _style(name, size, leading, bold=False, color=colors.black, **kw):
    return ParagraphStyle(name, fontName="Sales-Bold" if bold else "Sales", fontSize=size, leading=leading,
                          textColor=color, **kw)


LABEL = _style("label", 10.5, 13, True, BLUE, spaceAfter=7)
H1 = _style("h1", 25, 28, True, spaceAfter=7)
LEAD = _style("lead", 13, 18, color=MUTED, spaceAfter=12)
H2 = _style("h2", 15.5, 19, True, spaceBefore=6, spaceAfter=6)
BODY = _style("body", 12, 17)
SMALL = _style("small", 10, 13.5, color=MUTED)
BIG = _style("big", 25, 28, True)
CARD_T = _style("card_t", 12.5, 16, True)
CELL = _style("cell", 11.5, 15.5)
CELL_R = _style("cell_r", 11.5, 15.5, alignment=TA_RIGHT)
CELL_B = _style("cell_b", 11.5, 15.5, True)


def _t(value) -> str:
    """Текст для Paragraph. Обрезка: серый блок и строка таблицы не делятся между страницами, длинный текст уронил бы PDF."""
    text = str(value if value is not None else "")
    return escape(text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…")


def _word(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def _valid(checked_at: str | None) -> str:
    """«Проверено 24.12.2026, данные актуальны до 23.01.2027.» Без даты проверки срока нет."""
    if not checked_at:
        return ""
    end = datetime.fromisoformat(checked_at.replace("Z", "+00:00")) + timedelta(days=VALID_DAYS)
    return " Проверено %s, данные актуальны до %s." % (_day(checked_at), _day(end.isoformat()))


def _day(checked_at: str | None) -> str:
    """Московская дата: 2026-12-24T22:30:00Z -> 25.12.2026."""
    if not checked_at:
        return "дата неизвестна"
    return datetime.fromisoformat(checked_at.replace("Z", "+00:00")).astimezone(MSK).strftime("%d.%m.%Y")


class _Bar(Flowable):
    """Полоса доли: у скольких проверенных страниц есть проблема."""

    def __init__(self, share: float, width: float):
        super().__init__()
        self.share, self.width, self.height = max(0.0, min(1.0, share)), width, 5

    def draw(self):
        c = self.canv
        c.setFillColor(colors.HexColor("#e8eaee"))
        c.roundRect(0, 0, self.width, self.height, 2.5, stroke=0, fill=1)
        if self.share:
            c.setFillColor(BLUE)
            c.roundRect(0, 0, max(5, self.width * self.share), self.height, 2.5, stroke=0, fill=1)


def _box(rows, width=WIDTH, pad=12):
    """Серый блок со скругленными углами. Строки не разрываются: длинный список сюда не кладем."""
    table = Table([[rows]], colWidths=[width])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), GREY), ("ROUNDEDCORNERS", [7, 7, 7, 7]),
        ("LEFTPADDING", (0, 0), (-1, -1), pad), ("RIGHTPADDING", (0, 0), (-1, -1), pad),
        ("TOPPADDING", (0, 0), (-1, -1), pad - 2), ("BOTTOMPADDING", (0, 0), (-1, -1), pad), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return table


def _cards(items):
    """Карточки по две в ряд: (крупное число, подпись, пояснение)."""
    gap = 5 * mm
    width = (WIDTH - gap) / 2
    cells = [_box([Paragraph(_t(big), BIG), Spacer(1, 3), Paragraph(_t(name), CARD_T), Spacer(1, 2),
                   Paragraph(_t(note), SMALL)], width) for big, name, note in items]
    rows = [cells[i:i + 2] + [""] * (2 - len(cells[i:i + 2])) for i in range(0, len(cells), 2)]
    grid = Table([[a, "", b] for a, b in rows], colWidths=[width, gap, width])
    grid.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                              ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 5 * mm),
                              ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return grid


def _three(items):
    """Три карточки в ряд: (название, пояснение)."""
    gap = 4 * mm
    width = (WIDTH - 2 * gap) / 3
    a, b, c = (_box([Paragraph(_t(name), CARD_T), Spacer(1, 2), Paragraph(_t(note), SMALL)], width, 10) for name, note in items)
    row = Table([[a, "", b, "", c]], colWidths=[width, gap, width, gap, width])
    row.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return row


def _table(head, rows, widths):
    data = [[Paragraph(_t(h), CELL_B) for h in head]] + rows
    table = Table(data, colWidths=[WIDTH * w for w in widths], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), GREY), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
    return table


def _tone(text: str, key: str):
    return Paragraph("<font color='%s'><b>%s</b></font>" % (TONE.get(key, "#000000"), _t(text)), CELL)


def _findings(checks: list, issues: list) -> list:
    """Все, что нужно исправить, по порядку: ошибки, предупреждения, улучшения; внутри по охвату."""
    out = [{"title": c["summary"], "severity": c.get("severity") or "info", "why": c.get("detail"), "fix": c.get("fix"), "share": 1.0}
           for c in checks if c["status"] == "problem"]
    out += [{"title": "%s: %d из %d" % (i["title"], i["count"], i.get("of") or i["count"]), "severity": i["severity"], "why": None,
             "notice": audit_pages.is_notice(i),
             "fix": i.get("fix"), "share": i["count"] / max(1, i.get("of") or i["count"])} for i in issues]
    return sorted(out, key=lambda f: (RANK.get(f["severity"], 3), -f["share"]))


def _left(pages: dict | None) -> int:
    """Сколько найденных страниц осталось без проверки."""
    return max(0, ((pages or {}).get("total") or 0) - ((pages or {}).get("checked") or 0))


def _gaps(checks: list, pages: dict | None) -> list[str]:
    """Чего проверка не увидела. Пока список не пуст, вывод «в порядке» не пишем: нет данных это не успех."""
    out = [c["title"] for c in checks if c["status"] == "no_data" and (c.get("group") == "geo" or c["id"] in KEY_CHECKS)]
    if not (pages or {}).get("checked"):
        out.append("страницы сайта")
    elif (pages or {}).get("partial") or _left(pages):  # не ответили или не вошли в предел одной проверки
        out.append("часть страниц сайта")
    return out


def _verdict(counts: dict, gaps: list[str], pages: dict | None) -> tuple[str, str]:
    head, text = _verdict_seen(counts, bool(gaps))
    if gaps:
        text += " Проверить не удалось: %s%s." % (", ".join(gaps[:4]), " и другое" if len(gaps) > 4 else "")
    checked = (pages or {}).get("checked") or 0
    if checked and _left(pages):  # охват стоит рядом с выводом: на большом сайте смотрим не все
        text += " Смотрели %d %s из %d найденных." % (
            checked, _word(checked, "страницу", "страницы", "страниц"), checked + _left(pages))
    return head, text


def _verdict_seen(counts: dict, partial: bool) -> tuple[str, str]:
    errors, warnings = counts.get("errors") or 0, counts.get("warnings") or 0
    if errors:
        return ("Сайт работает, но есть ошибки, которые мешают поиску.",
                "Проверка нашла %d %s и %d %s. Ниже видно, что мешает, где именно и что исправить в первую очередь."
                % (errors, _word(errors, "вид ошибок", "вида ошибок", "видов ошибок"), warnings,
                   _word(warnings, "предупреждение", "предупреждения", "предупреждений")))
    if warnings:
        return ("Грубых ошибок нет. Есть что усилить.",
                "Проверка не нашла ошибок, но дала %d %s. Их стоит исправить до того, как добавлять новые страницы."
                % (warnings, _word(warnings, "предупреждение", "предупреждения", "предупреждений")))
    if partial:
        return "Проверить удалось не все.", "В том, что проверили, ошибок и предупреждений нет."
    return ("Техническая основа в порядке.",
            "Проверка не нашла ошибок и предупреждений. Значит, дальше результат зависит от содержания: на какие вопросы "
            "покупателей сайт отвечает, а на какие нет.")


class _Numbered(Canvas):
    """Номер страницы «01 / 06»: общее число известно только в конце, поэтому страницы дописываются при сохранении."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._pages = []

    def showPage(self):  # noqa: N802 - имя задает reportlab
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont("Sales", 10.5)
            self.setFillColor(colors.HexColor("#c9ccd1"))
            self.drawRightString(A4[0] - MARGIN, FOOT / 2 - 3.5, "%02d / %02d" % (self._pageNumber, len(self._pages)))
            super().showPage()
        super().save()


def _frame(host: str, day: str):
    label = host if len(host) <= 48 else host[:47] + "…"

    def draw(canvas, _doc):
        canvas.saveState()
        canvas.setFillColor(DARK)
        canvas.rect(0, A4[1] - BAND, A4[0], BAND, stroke=0, fill=1)
        canvas.rect(0, 0, A4[0], FOOT, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Sales-Bold", 17)
        canvas.drawString(MARGIN, A4[1] - BAND / 2 - 5.5, "Echo AI")
        canvas.setFont("Sales-Bold", 9.5)
        canvas.setFillColor(colors.HexColor("#c9ccd1"))
        canvas.drawRightString(A4[0] - MARGIN, A4[1] - BAND / 2 - 3.5, "%s  /  %s" % (label, day))
        canvas.setFillColor(colors.white)
        canvas.setFont("Sales-Bold", 10.5)
        canvas.drawString(MARGIN, FOOT / 2 - 3.5, "echo-ai.tech")
        canvas.restoreState()

    return draw


def document(title: str, host: str, day: str, sections: list, source: str, ours: tuple) -> bytes:
    """Разделы (название, содержимое) с шапкой, номерами и подписью об источнике. ours: наши предложения, источника у них нет."""
    story: list = []
    for n, (name, body) in enumerate(sections, 1):
        story += [*([PageBreak()] if n > 1 else []), Paragraph("%02d  /  %s" % (n, _t(name.upper())), LABEL), *body]
        if name not in ours:
            story += [Spacer(1, 10), Paragraph(_t(source), SMALL)]
    out = io.BytesIO()
    doc = BaseDocTemplate(out, pagesize=A4, title=title, author="Echo AI")
    frame = Frame(MARGIN, FOOT + 5 * mm, WIDTH, A4[1] - BAND - FOOT - 14 * mm, leftPadding=0, rightPadding=0,
                  topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(frames=[frame], onPage=_frame(host, day))])
    doc.build(story, canvasmaker=_Numbered)
    return out.getvalue()


def render(host: str, checked_at: str | None, data: dict, summary: dict, pages: dict | None, topics: list | None = None) -> bytes:
    """data, summary, pages: audit_checks.full, summary и pages с полным доступом. topics: пары (вопрос покупателя,
    материал), если их подготовил человек; без них раздела нет. Возвращает байты PDF."""
    parts = [*sections(host, checked_at, data, summary, pages, topics), ("Следующий шаг", _next())]
    return document("Диагностика сайта %s" % host, host, _day(checked_at), parts, source_line(checked_at), OURS)


def _next() -> list:
    return [
        Paragraph("Обсудим, с чего начать именно вам?", H1),
        Paragraph("Напишите тому, кто прислал вам этот отчет: вам покажут, как это работает, и ответят на вопросы.", LEAD),
        _box([Paragraph("О чем удобно спросить", H2), *[Paragraph("%d. %s" % (n, _t(q)), BODY) for n, q in enumerate(ASK, 1)]]),
        Spacer(1, 14), Paragraph("Сначала проверили на собственном сайте", H2),
        Paragraph("lida-ai.ru, проект основателя Echo AI, запущен в октябре 2026 года. За два месяца там вышло 394 статьи. У клиента "
                  "темп другой: не больше одной в день. Большинство статей в поиск Яндекса еще не попало.", BODY), Spacer(1, 10), _cards(CASE), Spacer(1, 4),
        Paragraph("Сравнения с таким же сайтом без нашей работы не было, поэтому не утверждаем, что рост вызван ею. Мест, трафика "
                  "и упоминаний не обещаем: они зависят не только от нас. Обещаем понятный процесс и честный замер.", SMALL)]


def source_line(checked_at: str | None) -> str:
    return "Источник: проверка сервером Echo AI, %s. Открыты только публичные страницы и служебные файлы сайта." % _day(checked_at)


def sections(host: str, checked_at: str | None, data: dict, summary: dict, pages: dict | None, topics: list | None = None,
             examples: int = MAX_URLS) -> list:
    """Разделы (название, содержимое): из них же собран отчет посетителя (audit_visitor_pdf). examples: адресов на находку."""
    _fonts()
    checks = data["checks"]
    issues = (pages or {}).get("issues") or []
    checked = (pages or {}).get("checked") or 0
    counts = summary.get("counts") or {}
    scores = summary.get("scores") or {}
    out: list[tuple[str, list]] = []

    def score(key):
        value = (scores.get(key) or {}).get("value")
        return "%d из 100" % value if isinstance(value, int) else "Нет данных"

    # 1. Главный вывод
    head, text = _verdict(counts, _gaps(checks, pages), pages)
    problems = sum(counts.get(k) or 0 for k in ("errors", "warnings", "info"))
    findings = _findings(checks, issues)
    total = (pages or {}).get("total") or checked
    body = [Paragraph("Как получать больше клиентов из поиска и нейросетей", H1),
            Paragraph("Диагностика сайта %s: что мешает поиску и нейросетям и с чего начать.%s" % (_t(host), _valid(checked_at)), LEAD),
            Paragraph(_t(head), H2), Paragraph(_t(text), BODY), Spacer(1, 12),
            _cards([
                (score("seo"), "Техническая оценка для поиска", "Оценка Echo AI, не Яндекса и не Google"),
                (score("geo"), "Готовность к нейросетям", "Доступность и разметка, не упоминания"),
                (str(problems), "Видов замечаний", "Ошибок %d, предупреждений %d, улучшений %d" % (
                    counts.get("errors") or 0, counts.get("warnings") or 0, counts.get("info") or 0)),
                (str(checked) if checked else "Нет данных", "Страниц проверено",
                 "Из %d найденных" % total if checked else "Страницы сайта получить не удалось"),
            ])]
    start = [f for f in findings if not f.get("notice")][:3]  # справка это не дело, с которого начинать
    if start:
        first = [Paragraph("С чего начать", H2)]
        first += [Paragraph("%d. %s" % (n, _t(f["fix"] or f["title"])), BODY) for n, f in enumerate(start, 1)]
        body += [_box(first), Spacer(1, 10)]
    body.append(_box([Paragraph("Что предлагает Echo AI", H2), Paragraph(
        "Работать над тем, чтобы на вопросы ваших покупателей отвечали вы: в Яндексе и Google, в российских и мировых нейросетях. "
        "Как именно, показано в конце отчета.", BODY)]))
    out.append(("Главный вывод", body))

    # 2 и 3. Проверки сайта и готовность к нейросетям
    def check_rows(group):
        return [[Paragraph(_t(c["title"]), CELL), _tone(STATUS[c["status"]], c["status"]), Paragraph(_t(c["summary"]), CELL)]
                for c in checks if c.get("group") == group]

    def to_fix(group):
        boxes = []
        for c in sorted(checks, key=lambda c: RANK.get(c.get("severity") or "info", 3)):
            if c.get("group") == group and c["status"] == "problem":
                block = [Paragraph(_t(c["summary"]), CARD_T)]
                if c.get("detail"):
                    block.append(Paragraph(_t(c["detail"]), CELL))
                if c.get("fix"):
                    block += [Spacer(1, 3), Paragraph("<b>Что сделать:</b> %s" % _t(c["fix"]), CELL)]
                boxes += [Spacer(1, 9), _box(block)]
        return boxes

    def title(group, bad, unknown, minor, good, blind):
        found = {c.get("severity") for c in checks if c.get("group") == group and c["status"] == "problem"}
        if found & {"error", "warning"}:
            return bad
        return unknown if blind else minor if found else good

    blind_site = any(c["id"] in KEY_CHECKS and c["status"] == "no_data" for c in checks)
    out.append(("Сайт в поиске", [
        Paragraph(title("site", "Поиску мешают настройки сайта", "Проверить удалось не все настройки",
                        "Настройки сайта можно улучшить", "Настройки сайта поиску не мешают", blind_site), H1),
        Paragraph("Может ли робот открыть сайт, прочитать его и найти все страницы.", LEAD),
        _table(("Как должно быть", "Итог", "Что увидели"), check_rows("site"), (0.38, 0.17, 0.45)), *to_fix("site")]))
    geo = check_rows("geo")
    if geo:
        unrated = (scores.get("geo") or {}).get("value") is None  # данных мало для оценки
        blind_geo = unrated or any(c["id"] in KEY_GEO and c["status"] == "no_data" for c in checks)
        out.append(("Нейросети", [
            Paragraph(title("geo", "Нейросетям трудно прочитать сайт", "Проверить готовность к нейросетям не удалось" if unrated else "Готовность к нейросетям проверена не полностью",
                            "Нейросети читают сайт, есть что улучшить", "Нейросети могут прочитать сайт", blind_geo), H1),
            Paragraph("Нейросети с поиском отвечают по страницам, которые смогли открыть и понять. Проверяем это условие.", LEAD),
            _table(("Как должно быть", "Итог", "Что увидели"), geo, (0.38, 0.17, 0.45)), *to_fix("geo"), Spacer(1, 10),
            _box([Paragraph("Чего этот отчет не показывает", CARD_T),
                  Paragraph("Упоминают ли компанию Алиса, ГигаЧат и ChatGPT, на каких местах сайт стоит в Яндексе и Google и кто "
                            "конкуренты. Эти замеры делаются отдельно, здесь их нет.", CELL)])]))

    # 4. Страницы
    if checked:
        rows: list = []
        for i in issues:
            of = i.get("of") or i["count"]
            line = Table([[Paragraph(_t(i["title"]), CARD_T), Paragraph("<b>%d</b> из %d" % (i["count"], of), CELL_R)]],
                         colWidths=[WIDTH * 0.8, WIDTH * 0.2])
            line.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                      ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                                      ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
            block = [line, _Bar(i["count"] / max(1, of), WIDTH), Spacer(1, 4)]
            note = "<font color='%s'><b>%s.</b></font> %s" % (TONE[i["severity"]], SEVERITY[i["severity"]], _t(i.get("fix") or ""))
            block.append(Paragraph(note, CELL))
            urls = i.get("pages") or []
            if urls:
                more = " и еще %d" % (i["count"] - examples) if i["count"] > examples else ""
                block.append(Paragraph("Например: %s%s" % ("; ".join(_t(u if len(u) <= MAX_URL else u[:MAX_URL] + "…") for u in map(unquote, urls[:examples])), more), SMALL))
            rows += [KeepTogether([*block, Spacer(1, 12)])]
        partial = bool((pages or {}).get("partial"))
        lead = "Проверили %d %s%s." % (
            checked, _word(checked, "страницу", "страницы", "страниц"), " из %d найденных" % total if total > checked else "")
        if issues:
            lead += " Полоса показывает, на какой доле страниц есть проблема."
        if partial:
            lead += " Обход остановлен раньше конца: остальные страницы не проверялись."
        out.append(("Страницы сайта", [
            Paragraph("Что поправить на страницах" if any(not audit_pages.is_notice(i) for i in issues) else "Страницы проверены не полностью" if partial
                      else "На проверенных страницах замечаний нет", H1),
            Paragraph(_t(lead), LEAD), *rows]))

    # 5. Материалы, если их подготовил человек
    if topics:
        out.append(("План материалов", [
            Paragraph("Какие материалы мы предлагаем подготовить", H1),
            Paragraph("Каждый материал отвечает на вопрос, который покупатель задает до покупки. Темы предварительные: перед "
                      "работой проверим спрос и то, что уже есть на сайте.", LEAD),
            _table(("Что хочет узнать клиент", "Что подготовит Echo AI"),
                   [[Paragraph(_t(q), CELL), Paragraph(_t(a), CELL)] for q, a in topics], (0.42, 0.58))]))

    # 6. Предложение: только то, что обещают сайт и оферта
    out.append(("Как мы поможем", [
        Paragraph("Как мы поможем, шаг за шагом", H1),
        Paragraph("Ведем продвижение под ключ. От вас нужны доступы и ответы о ваших услугах и ценах.", LEAD),
        _three(WHERE), Spacer(1, 12),
        _table(("Шаг", "Что делаем и что вы получаете"),
               [[Paragraph("%d. %s" % (n, _t(a)), CELL_B), Paragraph(_t(b), CELL)] for n, (a, b) in enumerate(STEPS, 1)], (0.27, 0.73))]))
    return out
