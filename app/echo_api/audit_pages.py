"""Проверки страниц, оценки SEO и GEO и сводка бесплатного аудита (контракт v2, решение 71). Чистые функции.

Группа seo_pages: 14 проверок на страницу (список PAGE_CHECKS), результат по сайту это «вид проблемы: сколько страниц».
Оценки (0-100) это оценки Echo AI по составу проверок, а не оценки Google или Яндекса и не прогноз позиций; состав
каждой оценки пишется словами в `explain`. Нет данных не снижает оценку и не повышает ее: проверка без данных в расчет
не входит, а при слишком малом числе проверок с данными оценка не выдается («нет данных»).
"""
import urllib.parse
from collections import Counter

from echo_api import audit_activity

ERROR, WARNING, INFO = "error", "warning", "info"
SEV_RANK = {ERROR: 0, WARNING: 1, INFO: 2}
PREVIEW_PAGES = 10
MAX_URLS_PER_ISSUE = 20
MIN_SITE_DATA = 3  # проверок сайта с данными, чтобы выдать оценку SEO
MIN_GEO_DATA = 3

TITLE_MIN, TITLE_MAX = 10, 70
DESC_MIN, DESC_MAX = 50, 300
THIN_WORDS = 100
SLOW_MS = 3000

SITE_PENALTY = {ERROR: 14, WARNING: 7, INFO: 2}  # снижение оценки SEO за одну найденную проблему сайта
PAGE_PENALTY = {ERROR: 12, WARNING: 6, INFO: 2}  # за вид проблемы на страницах, умножается на долю страниц
PAGE_PENALTY_CAP = 50
NOTE = "Оценка Echo AI по перечню проверок, не оценка Google или Яндекса и не прогноз позиций в поиске"


def severity_of_weight(weight):
    return ERROR if weight >= 7 else WARNING if weight >= 4 else INFO


# (id, важность, заголовок вида проблемы, совет, функция(страница) -> True проблема, False порядок, None нет данных)
def _ok_page(p):
    """Страница, которую мы прочитали и которой место в поиске. Заголовок, описание и текст проверяем только у таких: корзине
    и входу, закрытым от поиска, они для выдачи не нужны."""
    return _has_html(p) and not p.get("noindex")


def _key(url):
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    return host.removeprefix("www."), parts.path.rstrip("/"), parts.query


def own_pages(pages):
    """Страницы, которые поиск показал бы сами по себе: их и сравниваем на повторы. Без копий, у которых основным указан
    другой адрес (сортировка, фильтр), без листания списка и без второй записи того же адреса."""
    out, seen = [], set()
    for p in pages:
        if not _ok_page(p) or audit_activity.is_listing(p["url"]):
            continue
        try:
            own, main = _key(p["url"]), p.get("canonical") or p.get("canonical_header")
            if own in seen or main and _key(urllib.parse.urljoin(p["url"], main)) != own:
                continue
        except ValueError:  # канонический адрес не разобрать: считаем, что его нет
            pass
        seen.add(own)
        out.append(p)
    return out


def _has_html(p):
    """Страница сайта, которую мы прочитали: ответ ниже 400 и не страница защиты (blocked, rate_limited): ее заголовки
    и текст чужие, разбирать их как страницу сайта нельзя (Issue #970). Нет поля response_class: старый вид данных, ok."""
    return isinstance(p.get("status"), int) and p["status"] < 400 and p.get("response_class", "ok") == "ok"


def _c_status(p):
    s = p.get("status")
    if not isinstance(s, int) or p.get("response_class") in ("blocked", "rate_limited"):
        return None  # защита сайта (403, 429, заглушка) не битая страница: нет данных
    return s >= 400


def _c_noindex(p):
    return None if not _has_html(p) else bool(p.get("noindex"))


def _c_title_missing(p):
    return None if not _ok_page(p) else not p.get("title")


def _c_title_len(p):
    t = p.get("title")
    return None if not _ok_page(p) or not t else not (TITLE_MIN <= len(t) <= TITLE_MAX)


def _c_desc_missing(p):
    return None if not _ok_page(p) else not p.get("description")


def _c_desc_len(p):
    d = p.get("description")
    return None if not _ok_page(p) or not d else not (DESC_MIN <= len(d) <= DESC_MAX)


def _c_h1_missing(p):
    if not _ok_page(p) or p.get("js_shell"):  # оболочка с JS: h1 в коде нет, но он может быть на странице
        return None
    if p.get("truncated") and not p.get("h1"):  # страница прочитана не вся: h1 может быть после обреза
        return None
    return p.get("h1", 0) == 0


def _c_h1_multi(p):
    return None if not _ok_page(p) else p.get("h1", 0) > 1


def _c_canonical(p):
    return None if not _ok_page(p) else not (p.get("canonical") or p.get("canonical_header"))  # адрес из заголовка Link тоже canonical


def _c_alt(p):
    return None if not _ok_page(p) else p.get("imgs_no_alt", 0) > 0


def _c_viewport(p):
    return None if not _has_html(p) else not p.get("viewport")


def _c_slow(p):
    ms = p.get("elapsed_ms")
    return None if not _has_html(p) or not isinstance(ms, int) else ms > SLOW_MS


def _c_thin(p):
    return None if not _ok_page(p) or p.get("truncated") or p.get("js_shell") else p.get("words", 0) < THIN_WORDS


PAGE_CHECKS = (
    ("page_status", ERROR, "Страницы отвечают ошибкой (4xx, 5xx)",
     "Исправить или убрать ссылки на эти страницы; для удаленных поставить переадресацию 301 на близкую страницу.", _c_status),
    ("page_noindex", WARNING, "Страницы закрыты от индексации (noindex)",
     "Если страница должна быть в поиске, убрать метатег robots со значением noindex и заголовок X-Robots-Tag.", _c_noindex),
    ("title_missing", ERROR, "У страниц нет заголовка (title)",
     "Добавить уникальный заголовок на каждую страницу: о чем она, с главным запросом в начале.", _c_title_missing),
    ("title_length", WARNING, "Заголовок (title) слишком короткий или длинный",
     "Держать заголовок в пределах %d-%d знаков: длинный обрезается в выдаче, короткий почти ничего не говорит." %
     (TITLE_MIN, TITLE_MAX), _c_title_len),
    ("title_duplicate", WARNING, "Одинаковые заголовки (title) у разных страниц",
     "Сделать заголовок каждой страницы уникальным: поиск не отличает такие страницы друг от друга.", None),
    ("description_missing", WARNING, "У страниц нет описания (meta description)",
     "Написать для каждой важной страницы описание на 1-2 предложения: оно часто становится сниппетом в выдаче.", _c_desc_missing),
    ("description_length", INFO, "Описание (meta description) слишком короткое или длинное",
     "Уложить описание в %d-%d знаков." % (DESC_MIN, DESC_MAX), _c_desc_len),
    ("h1_missing", ERROR, "У страниц нет заголовка первого уровня (h1)",
     "Добавить один h1 на страницу: он говорит и людям, и роботам, о чем страница.", _c_h1_missing),
    ("h1_multiple", INFO, "На страницах несколько заголовков h1",
     "Оставить один h1, остальные сделать заголовками второго уровня (h2).", _c_h1_multi),
    ("canonical_missing", INFO, "Не указан канонический адрес (canonical)",
     "Добавить на страницы link rel=canonical с основным адресом: дубли с параметрами не будут разбавлять страницу.", _c_canonical),
    ("images_alt", WARNING, "У картинок нет описания (alt)",
     "Добавить alt к содержательным картинкам: описание видят поисковые роботы и программы для слабовидящих.", _c_alt),
    ("viewport_missing", WARNING, "Страницы не рассчитаны на телефон (нет viewport)",
     "Добавить метатег viewport и проверить вид страницы на телефоне.", _c_viewport),
    ("page_slow", WARNING, "Страницы отвечают медленно",
     "Проверить хостинг, кеширование и вес страниц. Это один запрос с нашего сервера, не замер для посетителей.", _c_slow),
    ("thin_content", INFO, "На страницах мало текста (меньше %d слов)" % THIN_WORDS,
     "Дополнить страницу содержательным текстом: ответами на вопросы клиента, ценами, условиями. Для служебных страниц это нормально.", _c_thin),
)
PAGE_CHECK_IDS = tuple(c[0] for c in PAGE_CHECKS)
assert len(PAGE_CHECKS) == 14

# noindex у страниц, которых нет в карте сайта: вход, корзина, согласия. Сайт сам не зовет их в поиск, это не поломка,
# а справка без снижения оценки. Хоть одна такая страница в карте (или карта не прочитана целиком), или закрыта больше
# чем NOINDEX_NOTICE_SHARE проверенных страниц (плагины сами убирают noindex из карты): предупреждение.
NOINDEX_NOTICE_SHARE = 0.25
NOINDEX_UNLISTED_TITLE = "Закрыты от индексации и не входят в карту сайта"
NOINDEX_UNLISTED_FIX = ("Обычно так и задумано (вход в кабинет, корзина, служебные страницы). Если какая-то из них "
                        "должна быть в поиске, убрать noindex и добавить ее в карту сайта.")


def is_notice(issue):
    return issue["id"] == "page_noindex" and issue["severity"] == INFO


def _short_path(url):
    rest = url.split("://", 1)[-1]
    path = rest[rest.find("/"):] if "/" in rest else "/"
    return path[:120]


def analyze(pages, cap=MAX_URLS_PER_ISSUE, notice=None):
    """Список страниц обхода -> список видов проблем [{id, title, severity, count, of, pages[], fix}] и число страниц с данными.
    count это число страниц с проблемой, of число страниц, где проверка дала данные (нет данных в долю не входит).
    cap: сколько адресов хранить в виде проблемы (None: все; нужно плану оптимизации для сравнения прогонов).
    notice: справка ли noindex, если это уже решено по всему сайту (None: решить по этим страницам)."""
    issues = []
    own = [p for p in own_pages(pages) if p.get("title")]
    dup_titles, own_ids = Counter(p["title"].lower() for p in own), {id(p) for p in own}
    for cid, sev, title, fix, fn in PAGE_CHECKS:
        bad, seen, unlisted = [], 0, True
        for p in pages:
            if cid == "title_duplicate":
                verdict = dup_titles[p["title"].lower()] > 1 if id(p) in own_ids else None
            else:
                verdict = fn(p)
            if verdict is None:
                continue
            seen += 1
            if verdict:
                bad.append(_short_path(p["url"]))
                unlisted = unlisted and p.get("in_sitemap") is False
        if bad:
            if cid == "page_noindex" and (unlisted and len(bad) <= seen * NOINDEX_NOTICE_SHARE if notice is None else notice):
                sev, title, fix = INFO, NOINDEX_UNLISTED_TITLE, NOINDEX_UNLISTED_FIX
            issues.append({"id": cid, "title": title, "severity": sev, "count": len(bad), "of": seen,
                           "pages": bad[:cap], "fix": fix})
    issues.sort(key=lambda i: (SEV_RANK[i["severity"]], -i["count"], PAGE_CHECK_IDS.index(i["id"])))
    return issues


def with_data(pages):
    return [p for p in pages if isinstance(p.get("status"), int)]


def build_pages(crawl):
    """Результат обхода -> блок `pages` для хранения. None: обход не запускался (отчет без страниц)."""
    if not isinstance(crawl, dict):
        return None
    pages = [p for p in (crawl.get("pages") or []) if isinstance(p, dict) and isinstance(p.get("url"), str)]
    got = with_data(pages)
    # справка или предупреждение о noindex решается один раз по всему обходу: открытая часть (первые 10) говорит то же,
    # что и полный отчет; обход, остановленный раньше конца, всего сайта не видел, и справки по нему нет
    notice = crawl.get("stop") is None and any(is_notice(i) for i in analyze(got))
    out = {"status": crawl.get("status") if crawl.get("status") in ("ok", "no_data") else "no_data",
           "reason": (crawl.get("reason") or None) and str(crawl["reason"])[:200],
           "checked": len(got), "attempted": len(pages), "found": max(int(crawl.get("found") or 0), len(pages)),
           "stop": crawl.get("stop") if isinstance(crawl.get("stop"), str) else None,
           "issues": analyze(got, notice=notice), "first": None}
    first = got[:PREVIEW_PAGES]
    out["first"] = {"checked": len(first), "issues": analyze(first, notice=notice)}
    return out


def pages_view(block, full):
    """Блок `pages` ответа. Открытая часть: проблемы по первым 10 страницам без адресов; полная: все проверенные с адресами."""
    if not isinstance(block, dict):
        return None
    checked, found = block.get("checked", 0), max(block.get("found", 0), block.get("checked", 0))
    partial = block.get("stop") in ("budget", "errors", "limited", "delay", "robots")
    base = {"status": block.get("status"), "reason": block.get("reason"), "stop": block.get("stop")}
    if full or checked <= PREVIEW_PAGES:
        issues = [dict(i) for i in block.get("issues", [])]
        if not full:
            for i in issues:
                i.pop("pages", None)
                i.pop("fix", None)
        return dict(base, scope="all", checked=checked, total=found, partial=partial, issues=issues)
    first = block.get("first") or {"checked": 0, "issues": []}
    issues = [{k: v for k, v in i.items() if k not in ("pages", "fix")} for i in first["issues"]]
    return dict(base, scope="first_10", checked=first["checked"], total=checked, partial=partial, issues=issues)


# ---------------------------------------------------------------- оценки и сводка

def _site_problems(checks):
    return [c for c in checks if c["group"] == "site" and c["status"] == "problem"]


def seo_score(checks, pages):
    """Оценка SEO: 100 минус штрафы за проблемы сайта и за виды проблем на страницах (с долей страниц)."""
    site = [c for c in checks if c["group"] == "site"]
    have = [c for c in site if c["status"] in ("ok", "problem")]
    got = pages.get("checked", 0) if isinstance(pages, dict) else 0
    if len(have) < MIN_SITE_DATA and got == 0:
        return {"value": None, "basis": None, "explain": [
            "Нет данных: проверок сайта с данными %d из %d, этого мало для оценки" % (len(have), len(site))]}
    site_pen = sum(SITE_PENALTY[c.get("severity") or severity_of_weight(c["weight"])] for c in _site_problems(checks))
    page_pen, kinds = 0.0, 0
    if got:
        for i in pages.get("issues", []):
            if is_notice(i):
                continue
            share = i["count"] / max(1, i.get("of") or got)
            page_pen += PAGE_PENALTY[i["severity"]] * min(1.0, 0.4 + 0.6 * share)
            kinds += 1
        page_pen = min(page_pen, PAGE_PENALTY_CAP)
    value = max(0, round(100 - site_pen - page_pen))
    explain = ["Проверок сайта с данными: %d из %d, проблем: %d (снижение на %d)" %
               (len(have), len(site), len(_site_problems(checks)), site_pen)]
    if got:
        explain.append("Проверено страниц: %d, видов проблем на страницах: %d (снижение на %d, не больше %d)" %
                       (got, kinds, round(page_pen), PAGE_PENALTY_CAP))
    else:
        explain.append("Страницы сайта не проверены, оценка по сайту в целом")
    explain.append("Проверки без данных в оценку не входят")
    return {"value": value, "basis": "site+pages" if got else "site", "explain": explain}


def geo_score(checks):
    """Оценка GEO: доля веса проверок группы geo, которые в порядке, среди проверок с данными."""
    geo = [c for c in checks if c["group"] == "geo"]
    have = [c for c in geo if c["status"] in ("ok", "problem")]
    if not geo:
        return {"value": None, "basis": None, "explain": ["Нет данных: проверки готовности к нейросетям не выполнялись"]}
    if len(have) < MIN_GEO_DATA:
        return {"value": None, "basis": "geo", "explain": [
            "Нет данных: проверок с данными %d из %d, этого мало для оценки" % (len(have), len(geo))]}
    total = sum(c["weight"] for c in have)
    good = sum(c["weight"] for c in have if c["status"] == "ok")
    return {"value": round(100 * good / total), "basis": "geo", "explain": [
        "Проверок готовности с данными: %d из %d; в порядке по весу: %d из %d" % (len(have), len(geo), good, total),
        "Это факты о доступности и разметке сайта, а не обещание попасть в ответы нейросетей"]}


def counts(checks, pages):
    c = Counter()
    for chk in _site_problems(checks) + [x for x in checks if x["group"] == "geo" and x["status"] == "problem"]:
        c[chk.get("severity") or severity_of_weight(chk["weight"])] += 1
    for i in (pages or {}).get("issues", []):
        c[i["severity"]] += 1
    return {"errors": c[ERROR], "warnings": c[WARNING], "info": c[INFO]}


def top_problems(shown_checks, page_issues):
    """До 3 самых заметных проблем из тех, что показываются посетителю (в открытой части скрытое не раскрывается)."""
    items = [{"id": c["id"], "title": c["title"], "severity": c.get("severity") or severity_of_weight(c["weight"]),
              "w": c["weight"]} for c in shown_checks if c["status"] == "problem"]
    items += [{"id": i["id"], "title": i["title"], "severity": i["severity"], "w": 3} for i in page_issues if not is_notice(i)]
    items.sort(key=lambda x: (SEV_RANK[x["severity"]], -x["w"]))
    return [{"id": x["id"], "title": x["title"], "severity": x["severity"]} for x in items[:3]]
