"""Вход генерации статей из согласованного плана стратегии (Issue #514, #320; docs/STRATEGY.md, раздел 6б).

Админ одной кнопкой получает архив в раскладке закрытого репозитория содержимого `content/<slug клиента>/`:
  plan.tsv         темы согласованного плана со статусом ok: slug, primary_query, intent, asset, decision, closest,
                   demand, ymyl
  site-pages.tsv   индекс страниц последнего плана оптимизации (адрес, title, H1): его читают проверка статей и
                   генерация
  brief-public.md  облачный бриф последней одобренной версии, побайтно, с записью в журнал выгрузки (решение 87)

Правила (честность, AGENTS.md):
- в план идут только темы согласованного плана, которые клиент не отклонил; «обновление» страницы сайта это правка
  страницы клиента, «обновление» своей статьи отложено (решение 33): обе в генерацию не идут, причина в `skipped`;
- slug «новой» темы это транслитерация запроса; `ymyl` по умолчанию «нет», сохраненная категория имеет приоритет;
  запрос и актив темы проходят проверку ПДн (модуль pii), как облачный бриф;
- план другого адреса или другого облачного брифа не выгружается; случайный slug `c-xxxxxxxx` выгрузка сама заменяет
  именем из адреса сайта (решение 825), отказ только если имя не назначить и slug свободен от привязок (тогда ручное
  переименование, Issue #457); собственный клиент Echo AI не выгружается: его папка лежит в публичном репозитории;
- в архиве нет контактов брифа и чисел Search Console и GA4: карточка темы их не содержит, бриф берется только из
  белого списка полей (brief.public_text).
Архив детерминирован: одни данные дают одни байты (фиксированные даты записей, порядок файлов, без сжатия).
Формат строк проверяется теми же правилами, что `scripts/generate_articles.py::load_plan` (тест сверяет): строка,
которую генерация отвергла бы целиком (и остановила запуск), в план не попадает, тема уходит в `skipped` с причиной.
"""
import io
import re
import zipfile

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import article_traits, client_slug, labels, page_trials, pii, service_hold, service_package, work_access
from echo_api import brief as brief_mod
from echo_api import site_pages as metrika_pages
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.models import Article, Client

RECIPIENT = "ech-content"
YMYL = ("нет", "медицина", "право", "финансы", "безопасность")  # как YMYL в scripts/check_articles.py
PLAN_COLS = ("slug", "primary_query", "intent", "asset", "decision", "closest", "demand", "ymyl")
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # как в scripts/generate_articles.py и publishing/base.py
MAX_SLUG = 150
TRANSLIT_MAX = 60
ASSET_MIN = st.ASSET_MIN
_BAD = re.compile(r"[\x00-\x1f\x7f<>\"]")
_SPACES = re.compile(r"\s+")
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)

MESSAGES = {
    "no_site": "У клиента не сохранен сайт: стратегии нет.",
    "not_approved": "Нет согласованного плана: его согласует система, "
                    "а если клиент согласует планы сам, план ждет его в кабинете.",
    "site_changed": "План устарел: после согласования сменился адрес сайта. Нужна новая версия плана и согласование.",
    "brief_changed": "План устарел: после согласования изменился облачный бриф. Нужна новая версия и согласование.",
    "no_topics": "В плане нет тем для генерации (обновления страниц и статей, отклоненные темы не выгружаются).",
    "slug_random": "Читаемое имя клиента (папка статей) из адреса сайта не назначить: адрес сайта без имени или все "
                   "варианты заняты: переименуйте клиента вручную в списке клиентов.",
    "public_client": "Это собственный клиент Echo AI: его папка лежит в публичном репозитории, а не в ech-content.",
    "stale": "План изменился после просмотра: откройте выгрузку заново и проверьте темы.",
    "ymyl_missing": "Для темы не удалось определить категорию.",
    "ymyl_bad": "Неверное значение ymyl: нет, медицина, право, финансы или безопасность.",
    "no_brief": "У клиента нет брифа: облачный бриф не из чего собрать.",
    "brief_stale": "Облачный бриф изменился после просмотра: откройте бриф клиента и одобрите новую версию.",
    "incomplete": "В облачном брифе не заполнены обязательные поля.",
    "pii_found": "В облачном брифе найдены персональные данные: исправьте бриф и одобрите его снова.",
    "not_approved_brief": "Нет одобренного облачного брифа: владельцу проекта нужно подтвердить его в «О компании» "
                          "(блок «Бриф для ИИ-автора»), при прежней анкете в «Брифе о компании».",
    "deletion_pending": "По клиенту есть заявка на удаление данных: бриф за пределы России не выгружается.",
    "delivery_full": "Срок тарифа истек. На весь оплаченный остаток уже есть статьи в очереди.",
    "work_unavailable": "Работы по сайту недоступны. Проверьте статус сайта, тариф и оплаченный период.",
    "service_hold": "Обслуживание клиента остановлено (заявка на удаление данных, статус аккаунта или сайт отключен "
                    "владельцем): план и бриф для генерации не выгружаются.",
}
BRIEF_ERRORS = {"no_brief": "no_brief", "stale": "brief_stale", "incomplete": "incomplete", "pii_found": "pii_found",
                "not_approved": "not_approved_brief", "deletion_pending": "deletion_pending"}


class GenerationError(Exception):
    def __init__(self, code: str, status: int = 409, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra

    @property
    def message(self) -> str:
        return MESSAGES.get(self.code, self.code)


_TR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
               ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"], strict=True))


def translit(query: str) -> str:
    """slug темы из запроса: латиница нижнего регистра, цифры, дефисы; до 60 знаков по границе слова. Буква не из
    русского алфавита и не латиница (украинская, арабская): пусто, тема не выгружается, а не слитый из кусков slug."""
    low = st.clean(query).lower()
    if any(ch.isalpha() and not ch.isascii() and ch not in _TR for ch in low):
        return ""
    out = "".join(_TR.get(ch, ch) for ch in low)
    out = re.sub(r"[^a-z0-9]+", "-", out).strip("-")
    if len(out) > TRANSLIT_MAX:
        cut = out[:TRANSLIT_MAX]
        out = (cut if out[TRANSLIT_MAX] == "-" or "-" not in cut else cut.rsplit("-", 1)[0]).strip("-")
    return out


def field(value) -> str:
    """Поле строки plan.tsv: без управляющих знаков, табуляций, кавычек и угловых скобок (generate_articles отвергает
    их и останавливает весь запуск)."""
    return _SPACES.sub(" ", _BAD.sub(" ", st.clean(value) if isinstance(value, str) else "")).strip()


def demand_text(demand) -> str:
    """`<число>, Вордстат, <регион>, <период>, ДД.ММ.ГГГГ` или `нет данных` (карточка статьи, CONTENT-QUALITY.md, 3).
    Запятая в регионе ломает разбор строки: заменяется на точку с запятой."""
    if not isinstance(demand, dict):
        return "нет данных"
    y, m, d = demand["checked_at"].split("-")
    region = field((demand.get("region") or "").replace(",", ";")) or "все регионы"
    return "%d, Вордстат, %s, %s, %s.%s.%s" % (demand["count"], region, demand["month"], d, m, y)


def _plain(value) -> str | None:
    """Ссылка без пробелов и запрещенных знаков (попадает в `обновление <ссылка>`), иначе None."""
    return value if isinstance(value, str) and value and field(value) == value and " " not in value else None


def rows_of(db: Session, client_id, plan_topics: list) -> tuple[list, list]:
    """(строки плана, пропущенные темы). Строка: словарь колонок plan.tsv без ymyl и ключ темы `key`."""
    keep = brief_mod.client_words(db, client_id)
    taken = {a for (a,) in db.execute(select(Article.slug).where(Article.client_id == client_id))}
    used: set = set()
    rows, skipped = [], []

    def skip(card, why, kind="not_new"):
        # kind: not_new (не «новая»: обновление, отказ), topic_set (тема отсеяна, нужен исправленный набор тем),
        # written (статья по теме уже есть); по нему шаг «ymyl» экрана «Стратегия» называет причину (PR #833)
        skipped.append({"key": card.get("key"), "query": card.get("query"), "reason": why, "kind": kind})

    for card in plan_topics:
        query, asset = field(card.get("query")), field(card.get("asset"))
        near = card.get("nearest") if isinstance(card.get("nearest"), dict) else None
        if card.get("decision") == "update":
            base = translit(query)
            if base and base in taken:
                skip(card, "статья со slug %s уже есть у клиента: тема уже выгружена и написана" % base, "written")
            elif near and near.get("kind") == "article":  # генератор такую строку пропустил бы молча (slug уже есть)
                skip(card, "правка опубликованной статьи отложена (решение 33): в генерацию не идет")
            else:
                skip(card, "обновление страницы сайта: правка страницы клиента (план оптимизации), в генерацию не идет")
            continue
        if card.get("decision") != "new":
            skip(card, "%s: в генерацию не идет" % st.DECISIONS.get(card.get("decision"), "решение не принято"))
            continue
        if not query:
            skip(card, "пустой запрос", "topic_set")
            continue
        # название из брифа с «ё» не прошла бы проверка статей: она смотрит и карточку, а карточку автор не правит
        segment, service = (field(card.get(k)).replace("ё", "е").replace("Ё", "Е") for k in ("segment", "service"))
        found = sorted(set(pii.kinds(query, names=False) + pii.kinds(asset, names=False)
                           + pii.kinds(segment, names=False) + pii.kinds(service, names=False)))
        if not found and any(labels.found(x, keep, full=True) for x in (query, asset, segment, service)):
            found = ["имя человека"]
        if found:  # plan.tsv уходит за пределы России, как облачный бриф (решение 87): без ПДн в теме
            skip(card, "в запросе, активе, отрасли или услуге похоже на ПДн (%s): исправьте набор тем"
                 % ", ".join(found), "topic_set")
            continue
        if len(asset) < ASSET_MIN:
            skip(card, "актив короче %d знаков: опишите его при следующей загрузке набора тем" % ASSET_MIN, "topic_set")
            continue
        base = translit(query)
        if not base:
            skip(card, "из запроса не получился slug", "topic_set")
            continue
        if base in taken:  # статья уже есть: генерация пропустила бы тему, а суффикс породил бы дубль статьи
            skip(card, "статья со slug %s уже есть у клиента: тема уже выгружена и написана" % base, "written")
            continue
        slug, n = base, 1
        while slug in used or slug in taken:  # суффикс не совпадает ни с темой плана, ни со статьей клиента
            n += 1
            slug = "%s-%d" % (base, n)
        used.add(slug)
        near = near or {}
        # человек или номер в адресе: как в списке страниц (hide_personal). slug бывает последней частью того же адреса
        closest = next((x for x in (_plain(near.get("url")), _plain(near.get("slug")))
                        if x and not labels.in_url(x, keep)), "нет")
        rows.append({"key": card["key"], "slug": slug, "primary_query": query, "intent": card["intent"], "asset": asset,
                     "decision": "новая", "closest": closest, "demand": demand_text(card.get("demand")),
                     **({"segment": segment} if segment else {}), **({"service": service} if service else {})})
    return rows, skipped


def dropped_topics(prep: dict) -> int:
    """Новые темы с ошибкой в наборе. Уже написанные статьи и обновления страниц не требуют исправления."""
    return sum(1 for item in prep["skipped"] if item["kind"] == "topic_set")


def prepare(db: Session, client: Client) -> dict:
    """Что войдет в выгрузку (без ymyl и без брифа) или GenerationError с причиной."""
    reason = service_hold.service_hold(db, client.id)
    if reason is not None and not brief_mod.deletion_pending(db, client.id):
        # приостановка, закрытие, удаление (#627): задания для генерации не собираются. Заявка на удаление отказывает
        # на шаге брифа своим кодом deletion_pending (решение 79): тот же результат, прежний код сохранен
        raise GenerationError("service_hold", hold=reason)
    today = service_package.today()
    if not work_access.allows(db, client.id, "generate", on=today):
        raise GenerationError("work_unavailable")
    plan = svc.approved_plan(db, client.id)
    if plan["status"] != "ok":
        raise GenerationError(plan["reason"])
    if client.slug in brief_mod.PUBLIC_REPO_CLIENTS:
        raise GenerationError("public_client")
    rows, skipped = rows_of(db, client.id, plan["topics"])
    if not rows:
        raise GenerationError("no_topics", skipped=skipped)
    if work_access.enforcing():
        slots = service_package.after_term_slots(db, client.id, today)
        if slots is not None and slots < len(rows):
            skipped.extend({"key": r["key"], "query": r["primary_query"], "kind": "delivery_limit",
                            "reason": "После окончания срока эта тема не помещается в оплаченный остаток."}
                           for r in rows[slots:])
            rows = rows[:slots]
            if not rows:
                raise GenerationError("delivery_full", skipped=skipped)
    # после «нет тем»: нечего передавать важнее имени. Случайный slug выгрузка сама заменит читаемым из адреса сайта
    # (решение 825), отказ только когда это невозможно
    if client_slug.needs_manual(db, client):
        raise GenerationError("slug_random")
    return {"plan": plan, "rows": rows, "skipped": skipped}


def site_pages(db: Session, client_id) -> list:
    """Свои страницы того же адреса: индекс обхода плана оптимизации и индекс страниц сайта по карте сайта (Issue #624),
    тот же список, что видит стратегия: [(url, title, h1)]. Нет индекса: пусто. Без страниц, которых на сайте уже нет
    (решение 1951): индекс отстает на недели, и автор сослался бы на снятую страницу."""
    site = svc.site_of(db, client_id)
    if site is None:
        return []
    from echo_api import page_check, page_merge  # page_merge тянет репозиторий сайта: импорт на месте
    from echo_api.publishing.page_links import page_id

    lost = page_merge.missing(db, site.id) | page_check.missing(db, client_id, site)
    out = []
    for p in svc.site_pages(db, client_id, site):
        if page_id(p["url"]) in lost:
            continue
        if field(p["url"]) and " " not in field(p["url"]):
            out.append((field(p["url"]), field(p.get("title")), field(p.get("h1"))))
    return out


def plan_tsv(rows: list, ymyl: dict) -> str:
    head = "# " + "\t".join(PLAN_COLS)
    # отрасль идет десятой колонкой после пустой date, услуга одиннадцатой: прежний генератор читает строку как раньше
    def extra(r):
        if r.get("service"):
            return ["", r.get("segment", ""), r["service"]]
        return ["", r["segment"]] if r.get("segment") else []

    body = ["\t".join([r["slug"], r["primary_query"], r["intent"], r["asset"], r["decision"], r["closest"], r["demand"],
                       ymyl[r["key"]], *extra(r)]) for r in rows]
    return "\n".join([head, *body]) + "\n"


# строка-комментарий в списке страниц: очередь (scripts/content_queue.py) не дает писать новое, тест сверяет текст
HOLD_MARK = "# new_articles=index_share_hold"


# у клиента есть канал в Дзене, ленту сайта он еще не принял и берет посты из Telegram клиента: автор пишет туда
# развернутый текст, а не короткий пост (scripts/social_posts.py, тест сверяет строку)
LONG_MARK = "# post_long=tg"
FORMATS_MARK = "# post_formats="  # вывод по откликам соцсетей (post_results), читает scripts/social_posts.py


# на сайте идет проверка ссылок (page_trials): новая статья ссылается только на главную, иначе ссылку получила бы и
# контрольная группа. Адресов групп здесь нет: это страницы, которые не прочитал Google, а его данные автору не отдаем
LINKS_HOME_MARK = "# links=home"


# потолок статей месяца (service_package.month_cap): generate_articles.py не ставит в месяц больше дат, чем он
MONTH_CAP_MARK = "# month_cap="


# страницы, которые люди уже находят в поиске (article_review.found_pages): автор набора тем привязывает их к темам и
# пишет рядом с ними больше (scripts/check_topic_set.py, тест сверяет строку). Строка на адрес, без чисел
FOUND_MARK = "# from_search="
FOUND_PAGES = 20


def found_lines(pages: list, found: list[str]) -> str:
    """Отметки страниц списка pages, до FOUND_PAGES. found: ключи site_pages.page_key, первой та, куда приходит больше
    людей; в файле адреса стоят по алфавиту, порядок о числах не говорит. Под одним ключом несколько адресов: берется
    адрес без параметров, а если его нет, чья это страница, неизвестно. Адрес, который поле темы не примет, пропущен."""
    listed: dict[str | None, list[str]] = {}
    for url, _title, _h1 in pages:
        if st.page_url_ok(url):
            listed.setdefault(metrika_pages.page_key(url), []).append(url)
    named = []
    for key in found:
        urls = listed.get(key, [])
        named += [url for url in urls if "?" not in url][:1] or (urls if len(urls) == 1 else [])
    return "".join(FOUND_MARK + url + "\n" for url in sorted(named[:FOUND_PAGES]))


def formats_line(standings: dict) -> str:
    """Одна строка «сеть:формат:слово» через запятую, без чисел; вывода нет, нет и строки."""
    said = ["%s:%s:%s" % (net, kind, word) for net, kinds in standings.items() for kind, word in kinds.items()]
    return FORMATS_MARK + ",".join(said) + "\n" if said else ""


def hide_personal(pages: list, keep: frozenset[str]) -> list:
    """Список страниц для авторов: в title и H1 вместо имен людей и контактов метки, спрятать не вышло: пусто. Страница,
    у которой личные данные в самом адресе, не уходит."""
    found = labels.Labels()

    def hide(text: str) -> str:
        try:
            return found.hide(text, keep=keep)
        except labels.Leak:
            return ""

    return [(url, hide(title), hide(h1)) for url, title, h1 in pages if not labels.in_url(url, keep)]


def site_pages_tsv(pages: list, keep: frozenset[str], hold: bool = False, long_posts: bool = False,
                   standings: dict | None = None, links_home: bool = False, found: list[str] | None = None,
                   works: dict | None = None, month_cap: int | None = None) -> str:
    pages = hide_personal(pages, keep)
    if not pages:
        return "# нет списка страниц сайта: обход плана оптимизации не выполнен или устарел\n"
    marks = (HOLD_MARK + "\n" if hold else "") + (LONG_MARK + "\n" if long_posts else "")
    marks += formats_line(standings or {}) + (LINKS_HOME_MARK + "\n" if links_home else "")
    marks += article_traits.mark(works or {}) + (found_lines(pages, found) if found else "")
    marks += f"{MONTH_CAP_MARK}{month_cap}\n" if month_cap else ""
    return marks + "# url\ttitle\th1\n" + "".join("\t".join(p) + "\n" for p in pages)


def stored_ymyl(prep: dict) -> dict:
    """Категории из карточек плана, включая значение по умолчанию."""
    return {t["key"]: t["ymyl"] for t in prep["plan"]["topics"] if t.get("ymyl")}


def check_ymyl(rows: list, given) -> dict:
    """Проверить категории по ключам тем. При отсутствии категории используется «нет»."""
    given = given if isinstance(given, dict) else {}
    out = {}
    for i, r in enumerate(rows):
        value = given.get(r["key"])
        if value is None or value == "":
            value = "нет"
        if value not in YMYL:
            raise GenerationError("ymyl_bad", 422, index=i, field="ymyl", query=r["primary_query"])
        out[r["key"]] = value
    return out


def archive(slug: str, files: dict) -> bytes:
    """zip без сжатия, с фиксированными датами и порядком: одинаковый вход дает одинаковые байты."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo("content/%s/%s" % (slug, name), date_time=_FIXED_DATE)
            info.compress_type, info.create_system, info.external_attr = zipfile.ZIP_STORED, 3, 0o644 << 16
            z.writestr(info, files[name])
    return buf.getvalue()


def preview(db: Session, client: Client) -> dict:
    """Что получит админ: темы плана, пропущенные с причиной, состояние брифа. Журнал не пишется."""
    out = {"slug": client.slug, "blocked": None, "topics": [], "skipped": [], "ymyl_values": list(YMYL),
           "slug_auto": client_slug.auto_candidate(db, client),  # имя, под которым выйдет архив (решение 825)
           "brief": None, "pages": len(site_pages(db, client.id))}
    state = brief_mod.public_state(db, client.id)
    out["brief"] = {"ready": state["ready"], "approved": state["approved"], "sha": state["sha"],
                    "deletion_pending": state["deletion_pending"]}
    try:
        prep = prepare(db, client)
    except GenerationError as exc:
        out["blocked"] = {"code": exc.code, "message": exc.message}
        out["skipped"] = exc.extra.get("skipped", [])
        return out
    plan = prep["plan"]
    out["version"], out["approved_at"], out["plan_sha"] = plan["version"], plan["approved_at"], plan["plan_sha"]
    shown = ("key", "slug", "primary_query", "decision", "closest", "demand")
    named = stored_ymyl(prep)
    cards = {t["key"]: t for t in plan["topics"]}
    out["topics"] = [{**{k: r[k] for k in shown}, "ymyl": named.get(r["key"], "нет"),
                      "ymyl_source": cards.get(r["key"], {}).get("ymyl_source",
                          "explicit" if r["key"] in named else "default")} for r in prep["rows"]]
    out["skipped"] = prep["skipped"]
    code = ("deletion_pending" if state["deletion_pending"] else "incomplete" if state["missing"]
            else "pii_found" if state["findings"] else None if state["approved"] else "not_approved_brief")
    if code:
        out["blocked"] = {"code": code, "message": MESSAGES[code]}
    return out


def export(db: Session, client: Client, admin_user, ymyl_given, plan_sha) -> tuple[bytes, dict]:
    """Собрать архив и записать выгрузку облачного брифа в журнал (тот же brief.export_public, получатель ech-content).
    Случайный slug сначала заменяется читаемым из адреса сайта (решение 825): архив и журнал копий брифа идут уже под
    ним; отказ дальше откатывает и смену имени (вызывающий делает rollback).
    Коммит делает вызывающий. Возвращает (zip, сводка для журнала платформы)."""
    client_slug.auto_assign(db, client.id)
    prep = prepare(db, client)
    if plan_sha != prep["plan"]["plan_sha"]:  # между просмотром и выгрузкой согласован другой план
        raise GenerationError("stale")
    given = ymyl_given if isinstance(ymyl_given, dict) else {}
    named = stored_ymyl(prep)
    # выбранное в выгрузке сильнее названного на экране «Стратегия»; не выбрано: берется названное (PR #833)
    ymyl = check_ymyl(prep["rows"], {r["key"]: given.get(r["key"]) or named.get(r["key"]) for r in prep["rows"]})
    full_sha = brief_mod.public_state(db, client.id)["full_sha"]
    try:
        exported = brief_mod.export_public(db, client.id, full_sha, admin_user.id, RECIPIENT)
    except brief_mod.BriefError as exc:
        raise GenerationError(BRIEF_ERRORS.get(exc.code, exc.code)) from None
    if prep["plan"]["brief_sha"] != exported["full_sha"]:  # бриф сменился между проверкой плана и выгрузкой
        raise GenerationError("brief_changed")
    files = {"brief-public.md": exported["text"].encode("utf-8"),
             "plan.tsv": plan_tsv(prep["rows"], ymyl).encode("utf-8"),
             "site-pages.tsv": site_pages_tsv(
                 site_pages(db, client.id), brief_mod.client_words(db, client.id),
                 links_home=page_trials.running(db, client.id) is not None,
                 month_cap=service_package.month_cap(db, client.id)[0]).encode("utf-8")}
    summary = {"version": prep["plan"]["version"], "plan_sha": prep["plan"]["plan_sha"], "topics": len(prep["rows"]),
               "skipped": len(prep["skipped"]), "brief_sha": exported["full_sha"]}
    return archive(client.slug, files), summary
