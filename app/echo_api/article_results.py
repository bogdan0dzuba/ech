"""Результаты по вышедшей статье: индексация, показы и клики до и после выхода (Issue #453, решение 126, B5.25).

Что собирается и откуда:
- Google Search Console (по выбранному клиентом сайту): показы, клики, CTR и средняя позиция страницы статьи за отрезки
  after7 и after28 (первые 7 и 28 дней, считая день выхода) и before7 и before28 (такие же отрезки до выхода). Каждый
  отрезок читается один раз, когда он весь закончился и данные окончательные (конец отрезка не позже «сегодня минус 3
  дня», как у суммарных чисел сайта), и больше не меняется. Нет строк = «нет данных», ноль не пишется. Страница, которой
  до выхода не было, до выхода строк не имеет: это «нет данных», а не ноль показов.
- Яндекс Вебмастер: состояние страницы в поиске (в поиске или не найдена) на дату проверки. Яндекс не отдает показы по
  странице через разрешенные нам методы: показов и кликов Яндекса по статье здесь нет, и экран так и говорит.
- В поиске ли страница в Google, мы не проверяем отдельным вызовом: есть показы страницы = она в поиске; нет показов не
  значит «нет в поиске».

Даты отрезков считаются по дню выхода в UTC; Search Console считает дни по тихоокеанскому времени, расхождение до
суток принято и названо в docs/CABINET.md.

Правила (AGENTS.md «Отчеты клиентам», «Честность»):
- у каждого числа источник, отрезок дат и дата получения; нет подключения, нет данных или прошло меньше 14 дней со дня
  выхода: «нет данных» или «рано судить», не ноль и не вывод (build_view отдает экрану это решение, не числа);
- эффект статье не приписывается: контрольной группы нет, это наблюдение; в ответе нет слов «причина» и «эффект»;
- Яндекс и Google не складываются: отдельные источники и отдельные строки;
- токены берутся тем же путем, что у сборщика чисел сайта (connections.access и refresh), числа Google пишутся под
  блокировкой строки подключения (google_metrics.guard): после «Отключить Google» (Issue #502) они не появляются, а
  уже собранные стираются (connections.erase_google_data); сбой одной страницы не отменяет остальные, прежние числа
  остаются; в базу идут только числа и закрытые коды сбоя, без текстов ответов и токенов;
- клиенты изолированы по client_id в каждом запросе; чужая публикация не читается и не пишется.
Запускается из token_health.main после сбора чисел сайта (тот же суточный таймер) и отдельно: `python -m
echo_api.article_results`. Выбор данных Яндекса делает сборщик Вебмастера (record_index)."""
import logging
import math
import os
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import crypto, job_health, service_hold
from echo_api import google_api as ga
from echo_api import google_metrics as gm
from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api import webmaster as wm
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget
from echo_api.collect_run import each_client, run_lock
from echo_api.models import (
    Article,
    ArticleDayPage,
    ArticleResult,
    ArticleSearchDay,
    Connection,
    Publication,
    Site,
    YandexQaDay,
    YandexQaRun,
    now,
)
from echo_api.page_address import in_section

log = logging.getLogger("echo_api.article_results")

LOCK_KEY = 453_000_453  # pg_advisory_lock: один сбор за раз
RUN_DEADLINE = 10 * 60  # секунд по умолчанию; остальные клиенты в следующий суточный прогон
LAG_DAYS = 5  # Search Console досчитывает последние дни не сразу, отрезок пишется один раз: запас (у чисел сайта 3)
MIN_AGE_DAYS = 14  # раньше судить рано: экран не показывает числа
MIN_GAP = timedelta(hours=6)  # между повторами отрезка, который закончился сбоем
RECHECK_GAP = timedelta(days=7)  # между повторами «строк нет», которое расходится с числами по дням (_shown)
MAX_PAGES = 200  # статей клиента, которые собирает Search Console (вызов на статью) и показывает экран, новые первыми;
# чтения Яндекса (record_index, record_search) берут все статьи: список адресов сайта приходит одним ответом
ZERO_DAY = {"impressions": 0, "clicks": 0, "position": None}  # день статьи, участвовавшей в чтении, без показов
MAX_CALLS = 40  # вызовов Search Console на клиента за прогон
SOURCE_GOOGLE = "google_search"
SOURCE_INDEX = "yandex_index"
SOURCE_YANDEX = "yandex_search"  # показы и клики Яндекса по адресу статьи (Issue #608, решение 154)
SPAN_ORDER = ("after7", "before7", "after28", "before28")
YANDEX_SPANS = ("after7", "after28")  # до выхода у Яндекса нет: строки чужих адресов не храним
QA_HISTORY_DAYS = 14  # Яндекс отдает две недели: день старше 13 дней перечитать уже нельзя
# Дни старше не нужны ни одному отрезку и удаляются. Дольше всех нужны недельному разбору статей (article_review): два
# окна по 28 дней до воскресенья, отчет собирается по пятницу (5 дней), остальное запас на пропущенные запуски
QA_RETAIN_DAYS = 70
# Порог окончательности дня (дней от сегодня, UTC): день засчитывается, только если последнее полное чтение было в этом
# возрасте или старше. Сервер меряет его сам (measured_final): возраст пересмотра за FINAL_RUNS дней чтений плюс 1 день
# (docs/research/yandex-query-analytics-2026-12.md, раздел 6, Issue #2069). Пересмотр одного сайта поднимает порог
# остальным не выше FINAL_DAYS_ASSUMED, дальше нужно подтверждение других сайтов (Issue #2147).
FINAL_RUNS = 7  # последних дней с полным измерением, по которым ставится порог
FINAL_RUN_DAYS = 7  # чтение меряет, если в нем столько дней с показами сравнили со вчерашним чтением
FINAL_DAYS_ASSUMED = 8  # предположение, пока измерений меньше FINAL_RUNS: видели пересмотр 5 дней, плюс запас
FINAL_DAYS_MIN = 3  # меньше не ставим, даже если пересмотров не видели: столько же ждут числа сайта
CONFIRM_SITES = 2  # сайтов с пересмотром такого возраста, чтобы он стал общим порогом
CONFIRM_SHARE = 0.1  # и не меньше этой доли измеренных сайтов: при тысяче сайтов два совпадения ничего не значат
FINAL_DAYS: int | None = None  # порог вручную вместо измерения (14 и больше выключает выводы по Яндексу)
# недельный отчет ждет воскресенья 3-5 дней, а день Яндекса окончателен позже: окна Яндекса в разборе статей и сигналах
# могут кончаться раньше остальных, но не больше чем на столько дней (хватает порогу 13 с запасом в один день)
QA_SHIFT_MAX = 11
QA_FLAG = "ECHO_YANDEX_ARTICLE_SEARCH"  # выключатель чтения мониторинга запросов; по умолчанию выключено
# сбой, общий для клиента: остальные страницы клиента в этот прогон не читаем
CLIENT_WIDE = frozenset({"rate_limited", "quota_exceeded", "forbidden", "scope_missing", "app_unavailable",
                         "unavailable"})
ORIGIN = {SOURCE_GOOGLE: "Google Search Console", SOURCE_INDEX: "Яндекс Вебмастер",
          SOURCE_YANDEX: "Яндекс Вебмастер, мониторинг запросов"}


def spans(published: date) -> dict[str, tuple[date, date]]:
    """Отрезки дат статьи (оба края включены): after7, after28 с дня выхода, before7, before28 до дня выхода."""
    day = timedelta(days=1)
    return {
        "after7": (published, published + 6 * day),
        "after28": (published, published + 27 * day),
        "before7": (published - 7 * day, published - day),
        "before28": (published - 28 * day, published - day),
    }


def ready_on(end: date) -> date:
    """С какого дня отрезок можно читать: конец не позже «сегодня минус 5 дней» (запас на досчет и часовые пояса)."""
    return end + timedelta(days=LAG_DAYS)


def _published_day(value: datetime) -> date:
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).date()


def site_pages(db: Session, client_id, limit: int | None = MAX_PAGES):
    """Вышедшие на сайт клиента статьи с адресом и датой выхода, не снятые: [(id публикации, адрес, дата выхода)].
    Новые первыми. Только этот клиент. limit None: все (чтения Яндекса, где список адресов сайта приходит целиком)."""
    rows = db.execute(
        select(Publication.id, Publication.url, Publication.published_at)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
               Publication.url.is_not(None), Publication.published_at.is_not(None), Article.withdrawn_at.is_(None))
        .order_by(Publication.published_at.desc(), Publication.id).limit(limit)
    ).all()
    return [(pid, url, _published_day(at)) for pid, url, at in rows]


# ---------- Яндекс: состояние страницы в поиске (вызывает сборщик Вебмастера) ----------

def record_index(db: Session, client_id, subject: str, host: str, present: set, key_of, attempted_at: datetime) -> int:
    """Записать состояние статей клиента в поиске Яндекса по полной выборке Вебмастера. present: ключи адресов в
    поиске (key_of(url) того же вида), host: имя сайта Вебмастера (статьи другого имени не относятся). Вызывать только
    при полной выборке: неполная отсутствие адреса не доказывает. Фиксирует транзакцию. Возвращает число строк."""
    written = 0
    for pid, url, _day in site_pages(db, client_id, limit=None):  # выборка Вебмастера полная: потолок не нужен
        if not host or ga.host_of(url) != host:
            continue
        state = "in_search" if key_of(url) in present else "not_in_search"
        row = db.get(ArticleResult, (pid, SOURCE_INDEX, "index"))
        if row is None:
            row = ArticleResult(publication_id=pid, source=SOURCE_INDEX, span="index", client_id=client_id)
            db.add(row)
        if row.attempted_at is not None and row.attempted_at > attempted_at:
            continue  # в базе прогон новее (два сборщика не должны возвращать старое состояние)
        row.subject, row.status, row.state, row.error = subject[:300], "ok", state, None
        row.fetched_at = row.attempted_at = attempted_at
        written += 1
    db.commit()
    return written


# ---------- Яндекс: показы и клики по адресу статьи по дням (Issue #608, решение 154) ----------

def yandex_enabled() -> bool:
    """Читать ли мониторинг запросов Вебмастера. Выключено по умолчанию: включает координатор после живой проверки
    прав на сайте (B5.5) отдельным шагом."""
    return os.getenv(QA_FLAG, "").strip().lower() in ("1", "true", "yes", "on")


def measured_final(db: Session, client_id=None) -> dict:
    """Порог окончательности дня и на чем он стоит: {"days", "basis": manual | measured | assumed, "runs": дней с
    измерением, "revised_runs", "revised_days", "max_age", "sites": измеренных сайтов, "confirmed": подтвержденный
    возраст, "sites_unset": сайтов без порога из-за своего пересмотра}. days None: порога нет, окончательного дня в двух
    неделях Яндекса не бывает (14 и больше) или ручное значение не годится.

    Порог общий, единственный запрос этого модуля без client_id: он говорит, как Яндекс досчитывает дни, а не о сайте.
    Из строк берутся только возраст пересмотра и число дней, чисел и адресов клиентов в них нет. Возраст становится
    общим, когда его подтвердили другие сайты (_confirmed); пересмотр одного сайта поднимает остальным порог сразу, но
    не выше FINAL_DAYS_ASSUMED. Опускает порог только полное измерение (FINAL_RUNS дней).
    client_id: порог этого клиента, не ниже пересмотра его собственного сайта: его дни менялись точно."""
    measuring = list(db.scalars(select(YandexQaRun.read_day).where(YandexQaRun.checked_days >= FINAL_RUN_DAYS)
                                .group_by(YandexQaRun.read_day).order_by(YandexQaRun.read_day.desc())
                                .limit(FINAL_RUNS)))
    enough = len(measuring) == FINAL_RUNS
    seen = select(func.count(func.distinct(YandexQaRun.read_day)), func.coalesce(func.sum(YandexQaRun.revised_days), 0),
                  func.max(YandexQaRun.revised_age)).where(YandexQaRun.revised_days > 0)
    if enough:  # меньше измерений: смотрим все сохраненные пересмотры
        seen = seen.where(YandexQaRun.read_day >= measuring[-1])
    runs, days, age = db.execute(seen).one()
    ages, own = _site_ages(db, measuring[-1] if enough else None, client_id)
    confirmed = _confirmed(ages)
    value = max(FINAL_DAYS_MIN if enough else FINAL_DAYS_ASSUMED, confirmed + 1,
                min(max(ages, default=-1) + 1, FINAL_DAYS_ASSUMED))
    sites_unset = sum(a + 1 >= QA_HISTORY_DAYS for a in ages)
    value = max(value, own + 1)
    basis = "measured" if enough else "assumed"
    if FINAL_DAYS is not None:
        value, basis, sites_unset = FINAL_DAYS, "manual", 0
    good = isinstance(value, int) and not isinstance(value, bool) and 1 <= value < QA_HISTORY_DAYS
    return {"days": value if good else None, "basis": basis, "runs": len(measuring), "revised_runs": runs,
            "revised_days": int(days), "max_age": age, "sites": len(ages),
            "confirmed": None if confirmed < 0 else confirmed, "sites_unset": sites_unset}


def _site_ages(db: Session, since: date | None, client_id) -> tuple[list[int], int]:
    """(наибольший возраст пересмотра каждого измеренного сайта, возраст у сайта client_id); -1: пересмотров не было.
    Сайт Вебмастера, подключенный в двух проектах, это один сайт: сам себя он не подтверждает."""
    rows = select(YandexQaRun.client_id, func.max(Site.webmaster_host_id), func.max(YandexQaRun.revised_age)).outerjoin(
        Site, Site.client_id == YandexQaRun.client_id).where(
        (YandexQaRun.checked_days > 0) | (YandexQaRun.revised_days > 0)).group_by(YandexQaRun.client_id)
    if since is not None:
        rows = rows.where(YandexQaRun.read_day >= since)
    ages: dict = {}
    own = None
    for cid, host, age in db.execute(rows):
        key = sh.norm_subject(host) if host else cid
        ages[key] = max(ages.get(key, -1), -1 if age is None else age)
        own = key if cid == client_id else own
    return list(ages.values()), ages.get(own, -1)


def _confirmed(ages: list[int]) -> int:
    """Возраст пересмотра, который видели не меньше CONFIRM_SITES сайтов и доли CONFIRM_SHARE измеренных; -1: нет."""
    need = max(CONFIRM_SITES, math.ceil(len(ages) * CONFIRM_SHARE))
    return sorted(ages, reverse=True)[need - 1] if len(ages) >= need else -1


def final_days(db: Session, client_id) -> int | None:
    """Порог окончательности дня клиента (measured_final) или None: отрезки и выводы по Яндексу не считаются."""
    return measured_final(db, client_id)["days"]


def watch_final(factory) -> bool:
    """После суточного сбора: есть ли общий порог. Пропал: команде уходит одно сообщение (job_health), пока не вернется.
    Порог, выключенный рукой (FINAL_DAYS), это решение, а не сбой."""
    with factory() as db:
        got = measured_final(db)
    if got["days"] is None and got["basis"] != "manual":
        job_health.off("yandex", "no_final_day")
        return False
    job_health.ok("yandex")
    return True


def search_was_read(db: Session, client_id) -> bool:
    """Есть ли у клиента хоть один прочитанный день Яндекса: нет, значит, сбор у него еще не шел."""
    return db.scalar(select(YandexQaDay.day).where(YandexQaDay.client_id == client_id).limit(1)) is not None


def _note_run(db: Session, client_id, read_day: date, checked: int, revised: int, age: int | None) -> None:
    """Запомнить, что показало чтение о пересмотре прошлых дней (YandexQaRun). Повторное чтение того же дня строку
    дополняет: измерение остается, если оно было хотя бы в одном из них."""
    row = pg_insert(YandexQaRun).values(client_id=client_id, read_day=read_day, checked_days=checked,
                                        revised_days=revised, revised_age=age)
    db.execute(row.on_conflict_do_update(index_elements=["client_id", "read_day"], set_={
        "checked_days": func.greatest(YandexQaRun.checked_days, row.excluded.checked_days),
        "revised_days": func.greatest(YandexQaRun.revised_days, row.excluded.revised_days),
        "revised_age": func.greatest(YandexQaRun.revised_age, row.excluded.revised_age)}))


def _merge_days(target: dict, days: dict) -> None:
    """Сложить дни двух адресов одной страницы (адрес с косой чертой и без): показы и клики суммой, позиция
    средним с весом показов; позиция без пары у дня с показами = позиции нет."""
    for day, slot in days.items():
        have = target.get(day)
        if have is None:
            target[day] = dict(slot)
            continue
        shows = have["impressions"] + slot["impressions"]
        weighted = [(v["impressions"], v["position"]) for v in (have, slot) if v["impressions"] > 0]
        position = None
        if weighted and all(p is not None for _, p in weighted):
            position = sum(w * p for w, p in weighted) / sum(w for w, _ in weighted)
        target[day] = {"impressions": shows, "clicks": have["clicks"] + slot["clicks"], "position": position}


def record_search(db: Session, client_id, subject: str, host: str, got: dict, read_at: datetime, key_of) -> Counter:
    """Записать одно чтение мониторинга запросов по адресам (webmaster_query_analytics_urls). Только полное чтение
    (complete): иначе отсутствие адреса ничего не доказывает, и ничего не пишется.

    Прочитанным считается окно Яндекса целиком: QA_HISTORY_DAYS дней по дату чтения (UTC) включительно, и при пустом
    ответе (count=0: у сайта нет показов, честный итог статей no_rows, а не gap; приемка PR 690, С2). Строки с днями
    вне окна (старше двух недель или позже даты чтения) не пишутся и дни не отмечают (С1: одна старая дата не делает
    прочитанными нулями дни, которых Яндекс не присылал). Для каждого дня окна одной транзакцией: отметка клиента
    (YandexQaDay: время и возраст чтения, суммы сайта) и строки наших статей (ArticleSearchDay; прежние строки дня
    заменяются). Строку дня получает каждая статья, участвовавшая в чтении (вышла, не снята, адрес на сайте
    Вебмастера; все статьи, без потолка MAX_PAGES), и без показов: нули. Нет строки = статья в чтение не входила
    (вне охвата: другой сайт, нет адреса, вышла позже), это не ноль (исследование article-pilot-20261218, раздел 11).
    День, который в базе уже прочитан позже (параллельный прогон), не трогается.

    Строка с неверными числами (bad_urls): если это адрес нашей статьи, не пишется ничего (qa_bad_own_row: иначе
    у статьи были бы ложные «нет строк»); чужая строка в суммы сайта не входит, пересмотры в таком чтении не
    считаются, прежние полные суммы дня остаются, а новый день получает суммы NULL (С8: иначе следующее чтение
    засчитало бы ложный пересмотр по заниженным суммам). Левее самого старого дня ответа (или при пустом ответе)
    день, у которого в базе были показы, не перезаписывается нулями (qa_kept_days, С9: окно Яндекса может быть
    короче 14 дней). О пересмотрах остается строка YandexQaRun без чисел сайта: по ней сервер ставит порог
    окончательности (measured_final). Возвращает (публичные счетчики, подробности): публичные только исходы и возрасты
    (решение 133: число клиентов и исходов), подробности (сколько адресов и статей нашлось) только для закрытого
    журнала службы. Фиксирует транзакцию."""
    counts, detail = Counter(), Counter()
    if not got.get("complete"):
        counts["qa_incomplete"] += 1
        return counts, detail
    read_day = read_at.astimezone(UTC).date()
    window = [read_day - timedelta(days=QA_HISTORY_DAYS - 1 - i) for i in range(QA_HISTORY_DAYS)]
    inside = {d.isoformat() for d in window}
    # все статьи сайта, без потолка MAX_PAGES: Яндекс отдает адреса сайта одним списком, лишних вызовов нет
    pages = [(pid, url) for pid, url, _day in site_pages(db, client_id, limit=None)
             if host and ga.host_of(url) == host]
    own = {key_of(url) for _, url in pages}
    bad = got.get("bad_urls") or []
    if bad:
        counts["qa_bad_rows"] += 1
        if any(key_of(url) in own for url in bad):
            counts["qa_bad_own_row"] += 1
            return counts, detail
    totals = {day: [0, 0] for day in window}
    by_key, outside, oldest = {}, False, None
    for url, days in got["urls"].items():
        kept = {}
        for day_s, slot in days.items():
            if day_s not in inside:
                outside = True
                continue
            day = date.fromisoformat(day_s)
            oldest = day if oldest is None or day < oldest else oldest
            totals[day][0] += slot["impressions"]
            totals[day][1] += slot["clicks"]
            kept[day_s] = slot
        _merge_days(by_key.setdefault(key_of(url), {}), kept)
    if outside:
        counts["qa_out_of_window"] += 1
    existing = {r.day: r for r in db.scalars(select(YandexQaDay).where(
        YandexQaDay.client_id == client_id, YandexQaDay.day.in_(window)).with_for_update())}
    # чтение с чужой неверной строкой сумм дня не обновляет, а возраст чтения обновляет: суммы в базе не новее
    # последнего чтения без таких строк, а оно всегда оставляет YandexQaRun
    summed = db.scalar(select(func.max(YandexQaRun.read_day)).where(YandexQaRun.client_id == client_id,
                                                                    YandexQaRun.read_day <= read_day))
    write = []
    checked = revised = 0  # дней с показами, сравненных со вчерашним чтением; из всех сравненных изменились
    revised_age = None
    for day in window:
        row = existing.get(day)
        if row is not None and row.read_at > read_at:
            continue  # в базе чтение новее
        same = row is not None and row.subject == subject
        if same and (oldest is None or day < oldest) and (row.impressions is None or row.impressions or row.clicks):
            # С9: левее самого старого дня ответа Яндекс, возможно, уже ничего не присылает (окно короче 14 дней):
            # день, где в базе были показы, нулями не перезаписываем, его итог остается от прошлого чтения
            counts["qa_kept_days"] += 1
            continue
        age = (read_day - day).days
        shows, clicks = totals[day]
        if not bad and row is not None and same and row.impressions is not None:
            # возраст, в котором прочитаны суммы дня в базе
            known = None if summed is None else min(row.read_age, (summed - day).days)
            checked += known is not None and age - known == 1 and bool(row.impressions or shows)
            if (row.impressions, row.clicks) != (shows, clicks):
                counts["qa_revised_days"] += 1
                counts["qa_revised_max_age"] = max(counts["qa_revised_max_age"], age)
                # после пропуска чтений день мог измениться в любой из пропущенных дней: доказан только первый
                if known is not None:
                    revised, revised_age = revised + 1, max(revised_age or 0, min(age, known + 1))
        if row is None:
            row = YandexQaDay(client_id=client_id, day=day)
            db.add(row)
        row.subject, row.read_at, row.read_age = subject[:300], read_at, age
        if not bad:
            row.impressions, row.clicks = shows, clicks
        elif not same:  # С8: суммы без неверной строки занижены: не храним, следующее чтение не сравнит с ними
            row.impressions = row.clicks = None
        write.append(day)
    if write:
        db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.client_id == client_id,
                                                  ArticleSearchDay.day.in_(write)))
        # строка у каждой статьи, участвовавшей в чтении, и за день без показов (нули): так «Яндекс не показывал»
        # отличается от «статья в чтение не входила» (нет строки: вне охвата, не ноль)
        values = []
        for pid, url in pages:
            days = by_key.get(key_of(url)) or {}
            for day in write:
                slot = days.get(day.isoformat()) or ZERO_DAY
                values.append({"publication_id": pid, "day": day, "client_id": client_id, "subject": subject[:300],
                               "impressions": slot["impressions"], "clicks": slot["clicks"],
                               "position": slot["position"], "read_at": read_at})
        if values:
            db.execute(insert(ArticleSearchDay), values)
    if not bad:
        _note_run(db, client_id, read_day, checked, revised, revised_age)
    old = read_day - timedelta(days=QA_RETAIN_DAYS)
    db.execute(delete(YandexQaRun).where(YandexQaRun.client_id == client_id, YandexQaRun.read_day < old))
    db.execute(delete(ArticleSearchDay).where(ArticleSearchDay.client_id == client_id, ArticleSearchDay.day < old))
    db.execute(delete(YandexQaDay).where(YandexQaDay.client_id == client_id, YandexQaDay.day < old))
    db.commit()
    counts["qa_days_written"] += len(write)
    if oldest is not None:  # длина окна, которое Яндекс реально присылает (вопрос Н2 исследования): ждем 13
        counts["qa_oldest_age"] = (read_day - oldest).days
    nonzero = [day for day in window if totals[day][0] > 0]
    if nonzero:
        detail["qa_newest_nonzero_age"] = (read_day - nonzero[-1]).days
    detail["qa_nonzero_days"] += len(nonzero)
    detail["qa_articles"] += len(pages)
    detail["qa_matched"] += sum(1 for _, url in pages if key_of(url) in by_key and by_key[key_of(url)])
    return counts, detail


def _yandex_window(db: Session, client_id, pid, subject: str, span_days: tuple[date, date], today: date,
                   limit: int):
    """Итог отрезка Яндекса: ("ok", числа), ("no_rows", None), ("gap", None) или None (решать рано).
    Каждый день проверяется отдельно: засчитан, если последнее полное чтение того же сайта было в возрасте дня не
    меньше порога и статья в этом чтении участвовала (есть строка дня, record_search). Незасчитанный день старше двух
    недель уже не дочитать: отрезок навсегда gap. Последний день отрезка еще не достиг порога: рано. Все дни
    засчитаны и показов и кликов нет ни в одном: no_rows (Яндекс адрес не показывал)."""
    start, end = span_days
    if (today - end).days < limit:
        return None
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    marks = {r.day: r for r in db.scalars(select(YandexQaDay).where(YandexQaDay.client_id == client_id,
                                                                    YandexQaDay.day.in_(days)))}
    rows = list(db.scalars(select(ArticleSearchDay).where(ArticleSearchDay.publication_id == pid,
                                                          ArticleSearchDay.day.in_(days),
                                                          ArticleSearchDay.subject == subject)))
    covered = {r.day for r in rows}
    missing = [d for d in days if d not in marks or marks[d].subject != subject or marks[d].read_age < limit
               or d not in covered]
    if missing:
        if any((today - d).days >= QA_HISTORY_DAYS for d in missing):
            return "gap", None
        return None
    if not any(r.impressions or r.clicks for r in rows):
        return "no_rows", None
    shows = sum(r.impressions for r in rows)
    clicks = sum(r.clicks for r in rows)
    weighted = [(r.impressions, r.position) for r in rows if r.impressions > 0]
    position = None
    if weighted and all(p is not None for _, p in weighted):
        position = round(sum(w * p for w, p in weighted) / sum(w for w, _ in weighted), 2)
    return "ok", {"impressions": shows, "clicks": clicks, "ctr": clicks / shows if shows else None,
                  "position": position if position is None or position >= 1 else None}


def close_spans(db: Session, client_id, subject: str, host: str, today: date) -> Counter:
    """Записать отрезки after7 и after28 Яндекса, которые уже решены (ok, no_rows или gap), один раз: решенный отрезок
    того же сайта не пересчитывается. Порога нет: ничего не пишется (qa_threshold_unset). Фиксирует."""
    counts = Counter()
    limit = final_days(db, client_id)
    if limit is None:
        counts["qa_threshold_unset"] += 1
        return counts
    done = {(r.publication_id, r.span): r for r in db.scalars(select(ArticleResult).where(
        ArticleResult.client_id == client_id, ArticleResult.source == SOURCE_YANDEX))}
    at = now()
    for pid, url, day in site_pages(db, client_id):
        if not host or ga.host_of(url) != host:
            continue
        win = spans(day)
        for span in YANDEX_SPANS:
            prev = done.get((pid, span))
            if prev is not None and prev.subject == subject:
                continue  # отрезок решен и не меняется
            got = _yandex_window(db, client_id, pid, subject, win[span], today, limit)
            if got is None:
                continue
            status, data = got
            row = prev
            if row is None:
                row = ArticleResult(publication_id=pid, source=SOURCE_YANDEX, span=span, client_id=client_id)
                db.add(row)
            data = data or {}
            row.subject, row.state = subject[:300], None
            row.status, row.error = ("error", "gap") if status == "gap" else (status, None)
            row.impressions, row.clicks = data.get("impressions"), data.get("clicks")
            row.ctr, row.position = data.get("ctr"), data.get("position")
            row.period_from, row.period_to = win[span]
            row.fetched_at = row.attempted_at = at
            counts["qa_spans_" + status] += 1
    db.commit()
    return counts


# ---------- Google: числа страницы по отрезкам ----------

def _plan(db: Session, client_id):
    """(id подключения, сайт Search Console, [(публикация, адрес, дата выхода)], уже собранное) или None."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id, provider=conns.GOOGLE)
    if site is None or conn is None or conn.status != "active" or not site.gsc_site_url:
        return None
    if go.GSC_SCOPE not in go.granted_set(conn.scopes):
        return None
    pages = [p for p in site_pages(db, client_id)
             if ga.gsc_matches(site.gsc_site_url, p[1]) and in_section(site.gsc_site_url, p[1])
             and ga.page_pattern(p[1]) is not None]  # негодные: не в лимит
    if not pages:
        return None
    done = {(r.publication_id, r.span): (r.subject, r.status, r.attempted_at)
            for r in db.scalars(select(ArticleResult).where(ArticleResult.client_id == client_id,
                                                            ArticleResult.source == SOURCE_GOOGLE))}
    return conn.id, site.gsc_site_url, pages, done, _shown(db, client_id, pages, done)


def _shown(db: Session, client_id, pages: list, done: dict) -> set:
    """Отрезки со «строк нет», за которые числа по дням (article_day_page) показы у статьи нашли: ответы расходятся, так
    было с адресами, где www или метки (Issue #875). Такой отрезок читается снова, но не чаще RECHECK_GAP: если Google
    ответил тем же, расхождение у него самого, и каждую ночь тратить на него вызов незачем (Issue #1823)."""
    out = set()
    for pid, _, day in pages:
        for span, (start, end) in spans(day).items():
            prev = done.get((pid, span))
            if prev is None or prev[1] != "no_rows" or now() - prev[2] < RECHECK_GAP:
                continue
            if db.scalar(select(ArticleDayPage.day).where(
                    ArticleDayPage.client_id == client_id, ArticleDayPage.source == SOURCE_GOOGLE,
                    ArticleDayPage.publication_id == pid, ArticleDayPage.day.between(start, end),
                    ArticleDayPage.impressions > 0).limit(1)) is not None:
                out.add((pid, span))
    return out


def _todo(pages, done, subject: str, today: date, at: datetime, shown: set | frozenset = frozenset()) -> list:
    """Отрезки, которые пора читать: закончились, окончательны и еще не собраны для этого сайта Search Console. shown:
    отрезки, чье «строк нет» расходится с числами по дням (_shown)."""
    out = []
    for pid, url, day in pages:
        win = spans(day)
        for span in SPAN_ORDER:
            start, end = win[span]
            if ready_on(end) > today:
                continue
            prev = done.get((pid, span))
            if prev is not None and prev[0] == subject:
                if prev[1] == "ok" or prev[1] == "no_rows" and (pid, span) not in shown:
                    continue  # отрезок собран и не меняется
                if at - prev[2] < MIN_GAP:
                    continue  # недавний сбой: не бьем в тот же отказ
            out.append((pid, url, span, start, end))
    return out


def _put(db: Session, client_id, pid, span, subject, status, started, data=None, error=None, period=None):
    row = db.get(ArticleResult, (pid, SOURCE_GOOGLE, span))
    if row is None:
        row = ArticleResult(publication_id=pid, source=SOURCE_GOOGLE, span=span, client_id=client_id)
        db.add(row)
    row.subject, row.status, row.error = subject[:300], status, error
    data = data or {}
    row.impressions, row.clicks = data.get("impressions"), data.get("clicks")
    row.ctr, row.position, row.state = data.get("ctr"), data.get("avg_position"), None
    row.period_from, row.period_to = period if period else (None, None)
    row.fetched_at, row.attempted_at = now(), started


def collect_one(factory, client_id, gateway, api, today: date | None = None, budget: Budget | None = None) -> Counter:
    """Один клиент: недостающие отрезки его статей. Счетчики исходов без данных клиента.

    budget: время клиента (Issue #523, решение 124, collect_budget): перед каждым запросом к Google проверяется, вышло
    ли оно; вышло: новых запросов нет, остальные страницы в следующем запуске (клиент считается один раз в
    client_timeout, прежние строки остаются)."""
    counts = Counter()
    today = today or now().date()
    if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная ступень остановки (#627): сбора нет
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        plan = _plan(db, client_id)
        db.rollback()
    if plan is None:
        counts["skipped"] += 1
        return counts
    conn_id, subject, pages, done, shown = plan
    todo = _todo(pages, done, subject, today, now(), shown)[:MAX_CALLS]
    if not todo:
        counts["nothing_to_do"] += 1
        return counts
    state = {}

    def token_for(db: Session) -> str:
        conn = db.get(Connection, conn_id, populate_existing=True)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        state["token"], state["blob"] = conns.access(db, conn, gateway)
        db.rollback()  # между запросами к Google строка не держится
        return state["token"]

    def reload(db: Session) -> str:
        conn = db.get(Connection, conn_id, populate_existing=True)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        rejected = state["blob"]
        state["token"], state["blob"] = conns.refresh(db, conn, gateway, lambda c: c.access_token_enc == rejected)
        db.rollback()
        return state["token"]

    for pid, url, span, start, end in todo:
        if budget is not None and budget.expired():
            counts["client_timeout"] += 1
            break
        started = now()
        with factory() as db:
            try:
                try:
                    token = state.get("token") or token_for(db)
                    try:
                        got = api.gsc_page_totals(token, subject, url, start.isoformat(), end.isoformat())
                    except ga.ApiError as e:
                        if e.code != "token_rejected":
                            raise
                        token = reload(db)
                        got = api.gsc_page_totals(token, subject, url, start.isoformat(), end.isoformat())
                except ga.ApiError as e:
                    db.rollback()
                    code = e.code if e.code in CLIENT_WIDE or e.code in ("token_rejected", "bad_id") else "error"
                    if gm.guard(db, client_id, SOURCE_GOOGLE, subject):
                        _put(db, client_id, pid, span, subject, "error", started, error=_code(code))
                        db.commit()
                    counts["error"] += 1
                    if code in CLIENT_WIDE or code == "token_rejected":
                        break  # общий сбой клиента: остальные страницы не читаем, прежнее остается
                    continue
                except conns.TemporaryError:
                    db.rollback()
                    counts["error"] += 1
                    break
                except crypto.KeyUnavailable:
                    db.rollback()
                    raise
                except (crypto.CryptoError, y.OAuthError):
                    db.rollback()
                    counts["skipped"] += 1
                    break  # отказ по существу статус «нужно действие» уже поставил: числа не пишем
                if not gm.guard(db, client_id, SOURCE_GOOGLE, subject):
                    counts["skipped"] += 1
                    break  # отключено или сменен сайт, пока шел запрос: ничего не записываем
                if got is None:
                    _put(db, client_id, pid, span, subject, "no_rows", started, period=(start, end))
                    counts["no_rows"] += 1
                else:
                    _put(db, client_id, pid, span, subject, "ok", started, data=got, period=(start, end))
                    counts["ok"] += 1
                db.commit()
            except crypto.KeyUnavailable:
                raise
            except Exception as e:  # noqa: BLE001 - одна страница не отменяет остальные; значения в журнал не пишем
                db.rollback()
                log.error("Результаты статей: сбор страницы упал (%s)", type(e).__name__)
                counts["error"] += 1
    return counts


def _code(code: str) -> str:
    return code if code in ("rate_limited", "quota_exceeded", "forbidden", "scope_missing", "app_unavailable",
                            "unavailable", "token_rejected", "bad_id") else "error"


def run(factory, gateway, api, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один сбор по всем клиентам с подключением Google и вышедшими статьями. Счетчики без данных клиентов.

    deadline: после него новых клиентов не начинаем; hard_stop: общий жесткий срок службы (token_health.HARD_STOP), у
    каждого клиента свой предел CLIENT_LIMIT, ограниченный им сверху (как у google_metrics, решение 124)."""
    counts = Counter()
    if not go.configured():
        counts["not_configured"] = 1
        return counts
    deadline = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        with factory() as db:
            # давно не собиравшиеся первыми: по самой ПОЗДНЕЙ попытке сбора Google (отрезок пишется один раз,
            # поэтому самая ранняя не растет), клиенты без записей первыми: прогон, упершийся
            # в срок, начнет следующий с тех, до кого не дошел
            last = (select(ArticleResult.client_id, func.max(ArticleResult.attempted_at).label("last"))
                    .where(ArticleResult.source == SOURCE_GOOGLE).group_by(ArticleResult.client_id).subquery())
            ids = list(db.scalars(
                select(Connection.client_id).outerjoin(last, last.c.client_id == Connection.client_id)
                .where(Connection.provider == conns.GOOGLE, Connection.status == "active")
                .order_by(last.c.last.asc().nulls_first(), Connection.created_at)))

        def collect(client_id) -> None:
            counts.update(collect_one(factory, client_id, gateway, api, budget=Budget(CLIENT_LIMIT, hard_stop)))

        each_client(ids, deadline, counts, collect, log, "Результаты статей: сбор клиента упал (%(error)s)",
                    factory=factory)
    return counts


def failed(counts: Counter) -> bool:
    return bool(counts["key_unavailable"] or counts["client_failed"] or counts["client_timeout"]
                or counts["not_collected"])


# ---------- ответ кабинета ----------

def _pct(value):
    return None if value is None else round(value * 100, 2)


def _window(row: ArticleResult | None, subject: str | None, span_days: tuple[date, date], today: date,
            reason: str | None) -> dict:
    """Один отрезок для экрана. Статусы: ok, no_rows (Google ответил без строк), pending (отрезок не закончился или
    еще не прочитан), error (последняя попытка не удалась, прежних чисел нет), unavailable (нет подключения или сайта
    Search Console; reason говорит, чего именно)."""
    start, end = span_days
    base = {"from": start.isoformat(), "to": end.isoformat(), "impressions": None, "clicks": None, "ctr": None,
            "position": None, "fetched_at": None, "source": ORIGIN[SOURCE_GOOGLE]}
    if reason is not None:
        return base | {"status": "unavailable", "reason": reason}
    if row is not None and row.subject == subject and row.status in ("ok", "no_rows"):
        out = base | {"status": row.status, "fetched_at": row.fetched_at.isoformat()}
        if row.status == "ok":
            out |= {"impressions": row.impressions, "clicks": row.clicks, "ctr": _pct(row.ctr),
                    "position": None if row.position is None else round(row.position, 2)}
        return out
    if ready_on(end) > today:
        return base | {"status": "pending", "ready_on": ready_on(end).isoformat()}
    if row is not None and row.subject == subject and row.status == "error":
        return base | {"status": "error", "error": row.error, "attempted_at": row.attempted_at.isoformat()}
    return base | {"status": "pending", "ready_on": None}


def _yandex_state(site, yandex, limit: int | None) -> str:
    """Можно ли показывать отрезки Яндекса: ok или причина (not_collected: сбор выключен; threshold_unset: порога
    окончательности дня нет; not_connected, action_required, no_site)."""
    if yandex is None or yandex.status == "revoked":
        return "not_connected"
    if yandex.status != "active":
        return "action_required"
    if site is None or not site.webmaster_host_id:
        return "no_site"
    if not yandex_enabled():
        return "not_collected"
    if limit is None:
        return "threshold_unset"
    return "ok"


def _yandex_view(row: ArticleResult | None, subject: str | None, span_days: tuple[date, date], early: bool,
                 reason: str | None, limit: int | None) -> dict:
    """Отрезок Яндекса для экрана. Статусы: too_early, unavailable (reason), ok, no_rows (Яндекс не прислал адрес ни за
    один день отрезка), gap (день отрезка не прочитан окончательным, дочитать нельзя: «нет данных»), pending."""
    start, end = span_days
    base = {"from": start.isoformat(), "to": end.isoformat(), "impressions": None, "clicks": None, "ctr": None,
            "position": None, "fetched_at": None, "source": ORIGIN[SOURCE_YANDEX]}
    if early:
        return base | {"status": "too_early"}
    if reason is not None:
        return base | {"status": "unavailable", "reason": reason}
    if row is not None and row.subject == subject:
        if row.status == "ok":
            return base | {"status": "ok", "fetched_at": row.fetched_at.isoformat(), "impressions": row.impressions,
                           "clicks": row.clicks, "ctr": _pct(row.ctr),
                           "position": None if row.position is None else round(row.position, 2)}
        if row.status == "no_rows":
            return base | {"status": "no_rows", "fetched_at": row.fetched_at.isoformat()}
        return base | {"status": "gap", "fetched_at": row.fetched_at.isoformat()}
    return base | {"status": "pending", "ready_on": (end + timedelta(days=limit)).isoformat() if limit else None}


def build_view(db: Session, client_id, today: date | None = None, hide_google: bool = False) -> dict:
    """Ответ GET /api/published/results: по каждой вышедшей на сайт статье индексация, четыре отрезка Google и два
    отрезка Яндекса (yandex_windows, Issue #608, решение 154; Яндекс и Google не складываются).

    hide_google: режим «поддержка», числа Google админу не показываются (решение 110): остаются статус и причина."""
    today = today or now().date()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    gconn = conns.get(db, client_id, provider=conns.GOOGLE)
    yandex = conns.get(db, client_id)
    limit = final_days(db, client_id)
    ystate = _yandex_state(site, yandex, limit)
    ysubject = sh.norm_subject(site.webmaster_host_id) if site is not None and site.webmaster_host_id else None
    yhost = ga.host_of(wm.origin_of(site.webmaster_host_id) or "") if ysubject else None
    subject = site.gsc_site_url if site is not None else None
    if gconn is None or gconn.status == "revoked":
        google = "not_connected"
    elif gconn.status != "active":
        google = "action_required"
    elif go.GSC_SCOPE not in go.granted_set(gconn.scopes):
        google = "no_permission"
    elif not subject:
        google = "no_site"
    else:
        google = "ok"
    pages = site_pages(db, client_id)
    article_of = {pid: aid for pid, aid in db.execute(
        select(Publication.id, Publication.article_id)
        .where(Publication.client_id == client_id, Publication.id.in_([p[0] for p in pages])))}
    rows = {(r.publication_id, r.source, r.span): r
            for r in db.scalars(select(ArticleResult).where(ArticleResult.client_id == client_id))}
    items = []
    for pid, url, day in pages:
        age = (today - day).days
        early = age < MIN_AGE_DAYS
        reason = None if google == "ok" else google
        if reason is None and not (ga.gsc_matches(subject, url) and in_section(subject, url)):
            reason = "other_site"  # адрес статьи не принадлежит выбранному сайту или разделу Search Console
        elif reason is None and ga.page_pattern(url) is None:
            reason = "unsupported_url"  # адрес с якорем или нестандартный: по нему страницу в Search Console не найти
        idx = rows.get((pid, SOURCE_INDEX, "index"))
        if idx is None or idx.status != "ok" or yandex is None or yandex.status != "active":
            idx = None  # Яндекс отключен или нужно действие: прежнее состояние как текущее не показываем
        index = {"source": ORIGIN[SOURCE_INDEX], "state": idx.state if idx is not None else None,
                 "checked_at": idx.fetched_at.isoformat() if idx is not None else None}
        win = spans(day)
        windows = {}
        for span in SPAN_ORDER:
            if early:
                w = {"status": "too_early", "from": win[span][0].isoformat(), "to": win[span][1].isoformat(),
                     "impressions": None, "clicks": None, "ctr": None, "position": None, "fetched_at": None,
                     "source": ORIGIN[SOURCE_GOOGLE]}
            else:
                w = _window(rows.get((pid, SOURCE_GOOGLE, span)), subject, win[span], today, reason)
            if hide_google:
                w = {"status": "support_hidden" if w["status"] in ("ok", "no_rows") else w["status"],
                     "from": w["from"], "to": w["to"], "impressions": None, "clicks": None, "ctr": None,
                     "position": None, "fetched_at": None, "source": w["source"]}
            windows[span] = w
        yreason = None if ystate == "ok" else ystate
        if yreason is None and ga.host_of(url) != yhost:
            yreason = "other_site"  # адрес статьи не на сайте Вебмастера: данных Вебмастера по нему нет
        ywindows = {span: _yandex_view(rows.get((pid, SOURCE_YANDEX, span)), ysubject, win[span], early, yreason,
                                       limit)
                    for span in YANDEX_SPANS}
        items.append({"publication_id": str(pid), "article_id": str(article_of[pid]), "url": url,
                      "published_on": day.isoformat(), "age_days": age, "too_early": early, "indexing": index,
                      "windows": windows, "yandex_windows": ywindows})
    return {"google": google, "yandex": ystate, "min_age_days": MIN_AGE_DAYS, "items": items}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        counts = run(session_factory(), go.GoogleGateway(), ga.GoogleApi())
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Результаты статей: сбор упал: %s", type(e).__name__)
        return 1
    print("итог результатов статей: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нет работы"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
