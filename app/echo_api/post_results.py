"""Отклик на посты в соцсетях и вывод, какой формат лучше (Issue #1131, docs/SOCIAL-POSTS.md, раздел 8).

Числа одного поста снимаются по одному разу, чтобы посты сравнивались в одном возрасте:
- просмотры, реакции, комментарии и пересылки: когда посту исполнилось AGE_DAYS дней. Telegram: открытая страница канала
  `t.me/s/<имя>`, без входа и ключа; ВКонтакте: сервисный ключ платформы (vk_reader). Площадка молчит: повтор каждый
  день, пока посту меньше GIVE_UP_DAYS: позже число уже другого возраста;
- переходы на сайт: визиты людей за первые AGE_DAYS дней по метке utm_campaign=echo, сети и странице входа, из Метрики
  клиента. Окно закрыто, поэтому читать его можно и позже, до VISITS_DAYS дней. Копия поста в Дзене несет метку Telegram
  и попадает к нему.
Нет данных это не ноль: состояние записано рядом кодом. Тексты постов и данные посетителей не хранятся.

Вывод (`standings`) своей таблицы не имеет и меняется раз в неделю: берутся числа, снятые до последнего понедельника.
Формат сравнивается с остальными форматами той же сети, меньше MIN_POSTS постов это «проверяем». Отмечаются не больше
одного лучшего и одного слабого.
Сначала переходы, а если их меньше MIN_VISITS на всю сеть, то просмотры. Наружу (в задание автору) уходит только слово
more или less, без чисел.
Запуск: из token_health после чтения статей.
"""
import logging
import math
import re
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from echo_api import article_contribution as ac
from echo_api import article_reading as reading
from echo_api import audit_activity, crypto, service_hold, vk_reader
from echo_api import connections as conns
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import day_turn, each_client
from echo_api.db_locks import client_first
from echo_api.models import Article, ArticleVariant, Publication, SocialPostStat, TgChannel, now
from echo_api.publishing.crosspost import CHANNELS
from echo_api.publishing.importer import POST_FORMATS
from echo_api.site_probe import ProbeError

log = logging.getLogger("echo_api.post_results")

MSK = timezone(timedelta(hours=3))
AGE_DAYS = 7
GIVE_UP_DAYS = 14
VISITS_DAYS = 30
VISITS_LAG = ac.LAG_DAYS  # числа Метрики за последние дни еще меняются
BEFORE_DAYS = 30  # за столько дней до поста ищем визиты: стоял ли уже счетчик
TG_REQUESTS = 3  # страниц канала за запуск, на странице около 20 постов
RUN_DEADLINE = 5 * 60
METRICS = ("ym:s:visits",)
WITH_VIEWS = ("tg", "vk")  # у Threads просмотры не снимаем: только переходы на сайт
DIMENSIONS = ("ym:s:date", "ym:s:UTMSource", "ym:s:startURL")
MOVED, NO_NAME, NOT_FOUND, UNAVAILABLE = "moved", "no_name", "not_found", "unavailable"
NO_DATA = "no_data"

LOOKBACK = timedelta(days=120)
MIN_POSTS = 4  # постов формата, и столько же остальных
MIN_VISITS = 30  # переходов на все сравниваемые посты сети: меньше сравнивать нечего, смотрим просмотры
MIN_VIEWS = 20  # просмотров на пост в среднем: в канале с десятком читателей просмотры ни о чем не говорят
# Заметная разница средних в ее стандартных ошибках. Подобрано на случайных рядах: у пяти одинаковых форматов по 4 поста
# ложный вывод выходит примерно в одном случае из десяти, а формат вдвое лучше по просмотрам виден в семи из десяти
EDGE = 2.5
MORE, TEST, LESS = "more", "test", "less"
SHOWN = 10  # последних постов сети на экране


# ---------- площадки ----------

class _Feed(audit_activity._Feed):
    """Страница t.me/s с реакциями: {номер поста: сумма}. Нет блока: нет и числа. Звезды это платеж, их не берем."""

    def __init__(self):
        super().__init__()
        self.reactions: dict[int, int] = {}
        self._reaction = False

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        classes = (dict(attrs).get("class") or "").split()
        if "tgme_reaction" in classes:
            self._reaction = "tgme_reaction_paid" not in classes
        elif any(c.startswith("tgme_widget_message") for c in classes):
            self._reaction = False

    def handle_data(self, data):
        super().handle_data(data)
        found = audit_activity._VIEWS.fullmatch(data.strip()) if self._reaction and self.posts else None
        if found:  # значок реакции приходит раньше числа и числом не бывает
            number = self.posts[-1][0]
            count = int(float(found[1]) * {"": 1, "K": 1000, "M": 1_000_000}[found[2].upper()])
            self.reactions[number] = self.reactions.get(number, 0) + count
            self._reaction = False


def read_telegram(name: str, posts: dict[int, date], fetch=None) -> dict:
    """{номер: {"views", "reactions"} или код}. posts: номер поста и день выхода. Имя канала могло перейти к чужому:
    пост с другим днем это не наш пост."""
    fetch = fetch or audit_activity.default_fetch
    out: dict = {}
    for _ in range(TG_REQUESTS):
        left = [n for n in posts if n not in out]
        if not left:
            break
        feed = _Feed()
        try:
            feed.feed(fetch("https://%s/s/%s?before=%d" % (audit_activity.HOST, name, max(left) + 1)))
        except ProbeError:
            break
        seen = {n: (day, views) for n, day, views in feed.posts}
        for n in left:
            day, views = seen.get(n, (None, None))
            if day is not None and abs((day - posts[n]).days) <= 1 and views is not None:
                out[n] = {"views": views, "reactions": feed.reactions.get(n)}
            elif n == max(left) or n >= (feed.lowest or n + 1):
                out[n] = NOT_FOUND  # страница дошла до этого номера, а поста на ней нет
    return {n: out.get(n, UNAVAILABLE) for n in posts}


# ---------- Метрика ----------

def read_visits(api, token: str, counter: int, first: date, last: date) -> dict:
    """{(сеть, ключ страницы, день): визиты} по нашим меткам. Отчет только целиком и без выборки."""
    got = api.metrika_table(token, counter, DIMENSIONS, METRICS, first, last, filters=ya.METRIKA_OUR_POSTS, sort=True)
    if got["sampled"]:
        raise ac.ReportError("sampled")
    if got["total_rows"] > len(got["rows"]):
        raise ac.ReportError("too_many_rows")
    out: dict = Counter()
    for row in got["rows"]:
        day, source, url = (d["name"] for d in row["dims"])
        try:
            at, visits = date.fromisoformat(day or ""), int(row["values"][0])
        except ValueError:
            raise ac.ReportError("bad_response") from None
        out[source, ac.url_key(url), at] += visits
    return out


def active_days(api, token: str, counter: int, first: date, last: date) -> set[date]:
    """Дни, за которые у счетчика есть хоть один визит. По ним видно, что счетчик тогда стоял: ноль переходов при
    молчащем счетчике это «нет данных»."""
    got = api.metrika_table(token, counter, ("ym:s:date",), METRICS, first, last, filters=ya.METRIKA_NO_ROBOTS)
    try:
        return {date.fromisoformat(row["dims"][0]["name"] or "") for row in got["rows"] if row["values"][0]}
    except ValueError:
        raise ac.ReportError("bad_response") from None


# ---------- сбор ----------

def _day(at: datetime) -> date:
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(MSK).date()


def _posts(db: Session, client_id, since: datetime) -> list:
    """Вышедшие посты: (публикация, формат или None, название статьи, адрес статьи на сайте). Новые первыми."""
    site = aliased(Publication)
    return list(db.execute(
        select(Publication, ArticleVariant.format, Article.title, site.url)
        .join(ArticleVariant, ArticleVariant.id == Publication.variant_id)
        .join(Article, Article.id == Publication.article_id)
        .outerjoin(site, (site.article_id == Publication.article_id) & (site.channel == "site"))
        .where(Publication.client_id == client_id, Publication.channel.in_(CHANNELS), Publication.status == "published",
               Publication.published_at >= since, Publication.external_id.is_not(None))
        .order_by(Publication.published_at.desc(), Publication.id)).all())


def _views_due(row: SocialPostStat | None, at: datetime, today: datetime) -> bool:
    return (row is None or row.views_state != "ok") and AGE_DAYS <= (today - at).days < GIVE_UP_DAYS


def _visits_due(row: SocialPostStat | None, at: datetime, today: date) -> bool:
    age = (today - _day(at)).days
    return (row is None or row.visits_state != "ok") and AGE_DAYS - 1 + VISITS_LAG <= age < VISITS_DAYS


def _read_channel(channel: str, target: str, items: dict[str, datetime], name: str | None, fetch, vk) -> dict:
    """{номер поста на площадке: числа или код}."""
    known = {int(x): x for x in items if re.fullmatch(r"[0-9]{1,18}", x)}
    out: dict = dict.fromkeys(items, NOT_FOUND)
    if channel == "tg":
        if not name:
            return dict.fromkeys(items, NO_NAME)
        got = read_telegram(name, {n: _day(items[x]) for n, x in known.items()}, fetch)
    elif channel == "vk":
        group = re.fullmatch(r"\D*(\d+)", target)
        got = vk(int(group[1]), sorted(known)) if group else {}
        if isinstance(got, str):
            return dict.fromkeys(items, got)
    else:
        return {}  # у Дзена чисел снаружи нет: остаются переходы
    return {**out, **{known[n]: said for n, said in got.items()}}


def collect_client(factory, client_id, yandex, budget: Budget, at: datetime | None = None, fetch=None,
                   vk=None) -> Counter:
    counts: Counter = Counter()
    at = at or now()
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        have = {r.publication_id: r for r in db.scalars(
            select(SocialPostStat).where(SocialPostStat.client_id == client_id))}
        rows = _posts(db, client_id, at - timedelta(days=VISITS_DAYS + 1))
        tg = db.scalar(select(TgChannel).where(TgChannel.client_id == client_id, TgChannel.status == "active"))
        channel_now, name = (tg.chat_id, tg.chat_username) if tg is not None else (None, None)
        subject = reading._plan(db, client_id)
        views: dict = {}
        visits = []
        for pub, _format, _title, url in rows:
            row = have.get(pub.id)
            if row is not None and row.external_id != pub.external_id:
                row = None  # пост удалили и выпустили заново: числа прежнего к нему не относятся
            # сколько снято раньше: по одному nothing_to_do не видно, числа уже записаны или мерить еще нечего
            counts["posts"] += 1
            for had in ("views", "visits"):
                if row is not None and getattr(row, had + "_state") == "ok":
                    counts[had + "_saved"] += 1
            if pub.channel in WITH_VIEWS and _views_due(row, pub.published_at, at):
                views.setdefault((pub.channel, pub.target or ""), {})[pub.external_id] = (pub.id, pub.published_at)
            if url and _visits_due(row, pub.published_at, _day(at)):
                visits.append((pub.id, pub.external_id, pub.channel, ac.url_key(url), _day(pub.published_at)))
        db.rollback()
    if not views and not visits:
        counts["nothing_to_do"] += 1
        return counts
    for (channel, target), items in views.items():
        if budget.expired():
            counts["client_timeout"] += 1
            return counts
        if channel == "tg" and target != channel_now:
            got = dict.fromkeys(items, MOVED)  # клиент сменил канал: имени прежнего мы не храним
        else:
            got = _read_channel(channel, target, {x: when for x, (_id, when) in items.items()}, name, fetch,
                                vk or vk_reader.post_numbers)
        for external, said in got.items():
            values: dict = said if isinstance(said, dict) else {}
            state = said if isinstance(said, str) else NO_DATA if said["views"] is None else "ok"
            _save(factory, client_id, items[external][0], external, at, views_state=state, **values)
            counts["views_%s" % state] += 1
    if visits:
        counts.update(_collect_visits(factory, client_id, yandex, subject, visits, budget, at))
    return counts


def _collect_visits(factory, client_id, yandex, subject, posts: list, budget: Budget, at: datetime) -> Counter:
    counts: Counter = Counter()
    if subject is None or yandex is None:
        code = "not_connected" if subject is None else "skipped"
        if subject is None:
            for pid, external, *_ in posts:
                _save(factory, client_id, pid, external, at, visits_state=code)
        counts["visits_" + code] += 1
        return counts
    gateway, api = yandex
    first = min(day for *_, day in posts)
    last = max(day for *_, day in posts) + timedelta(days=AGE_DAYS - 1)
    code, got = "ok", {}
    active: set[date] = set()
    try:
        token = reading._token(factory, client_id, gateway, {}, budget)
        budget.check()
        got = read_visits(api, token, int(subject), first, last)
        budget.check()
        active = active_days(api, token, int(subject), first - timedelta(days=BEFORE_DAYS), last)
    except ClientTimeout:
        counts["client_timeout"] += 1
        return counts
    except (ya.ApiError, ac.ReportError) as e:
        code = "http_bad_request" if getattr(e, "detail", None) == "http_bad_request" else ac._code(e)
    except crypto.KeyUnavailable:
        raise
    except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
        counts["skipped_" + type(e).__name__.lower()] += 1  # echo-ctl печатает ключи только из a-z и _
        return counts
    counts["visits_" + code] += 1
    late = any((_day(at) - day).days >= GIVE_UP_DAYS - 1 for *_, day in posts)
    if late and code in ("bad_response", "http_bad_request"):
        counts["reading_rejected"] = 1  # несколько дней подряд: имя группировки не то, само не пройдет
    for pid, external, channel, key, day in posts:
        said, total = code, None
        if code == "ok":
            week = [day + timedelta(days=n) for n in range(AGE_DAYS)]
            if min(active, default=date.max) <= day and not active.isdisjoint(week):
                # поста в полном отчете нет: по его ссылке никто не пришел, это ноль, а не пропуск
                total = sum(got.get((channel, key, d), 0) for d in week)
            else:
                counts["visits_no_data"] += 1
                said = NO_DATA  # счетчик поставили или сменили позже выхода поста либо он молчал всю неделю
        _save(factory, client_id, pid, external, at, subject=subject, visits_state=said, visits=total)
    return counts


def _save(factory, client_id, publication_id, external_id: str, at: datetime, subject: str | None = None,
          **values) -> None:
    with factory() as db:
        client_first(db, client_id)  # порядок db_locks: клиент, подключение, публикация; так же идет удаление клиента
        if subject is not None and not reading._still_same(db, client_id, subject):
            return  # Яндекс отключили или сменили счетчик, пока отчет шел
        pub = db.scalar(select(Publication).where(Publication.id == publication_id, Publication.client_id == client_id)
                        .with_for_update())
        if pub is None or pub.status != "published" or pub.external_id != external_id:
            return  # пост удалили или выпустили заново
        row = db.get(SocialPostStat, publication_id)
        if row is not None and row.external_id != external_id:
            db.delete(row)
            db.flush()
            row = None
        if row is None:
            row = SocialPostStat(publication_id=publication_id, client_id=client_id, external_id=external_id)
            db.add(row)
        for key, value in values.items():
            setattr(row, key, value)
        if "views_state" in values:
            row.views_at = at
        if "visits_state" in values:
            row.visits_at = at
        db.commit()


def due_clients(factory, at: datetime | None = None) -> list:
    """Клиенты со свежими постами, очередь дня (collect_run.day_turn): последним не должен быть всегда один."""
    at = at or now()
    since = at - timedelta(days=VISITS_DAYS + 1)
    with factory() as db:
        ids = list(db.scalars(select(Publication.client_id).where(
            Publication.channel.in_(CHANNELS), Publication.status == "published",
            Publication.published_at >= since).distinct().order_by(Publication.client_id)))
    return day_turn(ids, _day(at).toordinal())


def run(factory, yandex=None, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    counts: Counter = Counter()
    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE

    def collect(client_id) -> None:
        counts.update(collect_client(factory, client_id, yandex, Budget(CLIENT_LIMIT, hard_stop)))

    each_client(due_clients(factory), stop_at, counts, collect, log, "отклик постов: клиент упал (%(error)s)",
                "ключ шифрования токенов недоступен: переходы с постов не читались", yandex, factory=factory)
    return counts


def failed(counts: Counter) -> bool:
    return bool(counts["reading_rejected"] or counts["key_unavailable"] or counts["client_failed"])


# ---------- вывод ----------

def monday(at: datetime) -> datetime:
    """Начало недели по Москве: вывод считается на этот момент и до следующего понедельника не меняется."""
    day = _day(at)
    return datetime.combine(day - timedelta(days=day.weekday()), datetime.min.time(), MSK)


def _means(numbers: dict[str, list]) -> tuple[dict, float]:
    """Средние log(1 + число) по форматам и общий разброс постов внутри формата: логарифм, чтобы один удачный пост не
    решал за весь формат. Разброс не меньше случайного разброса самого счета, иначе ровные ряды 9 и 7 выглядели бы
    доказательством."""
    logs = {f: [math.log1p(v) for v in values] for f, values in numbers.items() if values}
    mean = {f: sum(x) / len(x) for f, x in logs.items()}
    inside = sum((v - mean[f]) ** 2 for f, x in logs.items() for v in x)
    every = [v for values in numbers.values() for v in values]
    return mean, max(inside / (len(every) - len(logs)), 1 / (1 + sum(every) / len(every)))


def _extremes(numbers: dict[str, list]) -> dict[str, str]:
    """Не больше одного лучшего и одного слабого. Сначала самый заметный, следующий сравнивается уже без него: иначе
    один удачный формат записал бы в слабые все остальные, одинаковые между собой."""
    mean, spread = _means(numbers)
    left = {f: len(values) for f, values in numbers.items() if values}
    said: dict[str, str] = {}
    while True:
        found = []
        for f, count in left.items():
            rest = {g: n for g, n in left.items() if g != f}
            others = sum(rest.values())
            if count < MIN_POSTS or others < MIN_POSTS:
                continue
            gap = mean[f] - sum(mean[g] * n for g, n in rest.items()) / others
            edge, word = abs(gap) / math.sqrt(spread * (1 / count + 1 / others)), MORE if gap > 0 else LESS
            if edge >= EDGE and word not in said.values():
                found.append((edge, word == MORE, f, word))
        if not found:
            return said
        _edge, _more, f, word = max(found)
        said[f] = word
        del left[f]


def judge(posts: list[tuple[str, int | None, int | None]]) -> dict:
    """posts: (формат, переходы, просмотры) одной сети. {"basis": visits, views или None, "states": {формат: слово}}."""
    for basis, index in (("visits", 1), ("views", 2)):
        numbers: dict[str, list] = {f: [p[index] for p in posts if p[0] == f and p[index] is not None]
                                    for f in POST_FORMATS}
        sizes = [len(values) for values in numbers.values()]
        total = sum(v for values in numbers.values() for v in values)
        enough = total >= MIN_VISITS if basis == "visits" else total >= MIN_VIEWS * sum(sizes)
        if enough and any(n >= MIN_POSTS and sum(sizes) - n >= MIN_POSTS for n in sizes):
            return {"basis": basis, "states": {**dict.fromkeys(POST_FORMATS, TEST), **_extremes(numbers)}}
    return {"basis": None, "states": dict.fromkeys(POST_FORMATS, TEST)}


def _measured(db: Session, client_id, since: datetime) -> list:
    """(публикация, формат, название, числа или None): числа только нынешнего поста, а не удаленного до него."""
    rows = db.scalars(select(SocialPostStat).where(SocialPostStat.client_id == client_id))
    have = {r.publication_id: r for r in rows}
    return [(p, f, title, row if (row := have.get(p.id)) is not None and row.external_id == p.external_id else None)
            for p, f, title, _url in _posts(db, client_id, since)]


def _judged(rows: list, channel: str, at: datetime) -> tuple[dict, list]:
    """Вывод по сети и числа, на которых он стоит: [(формат, переходы, просмотры)]. Только снятые до понедельника и
    только у постов нынешнего канала: в прежнем были другие читатели."""
    start = monday(at)
    mine = [(p, f, s) for p, f, _title, s in rows if p.channel == channel]
    used = []
    for p, f, s in mine:
        if f in POST_FORMATS and s is not None and p.target == mine[0][0].target:
            visits = s.visits if s.visits_at is not None and s.visits_at < start else None
            views = s.views if s.views_at is not None and s.views_at < start else None
            if visits is not None or views is not None:
                used.append((f, visits, views))
    return judge(used), used


def standings(db: Session, client_id, at: datetime) -> dict:
    """{сеть: {формат: more или less}}: только те, где вывод есть."""
    rows = _measured(db, client_id, monday(at) - LOOKBACK)
    out = {}
    for channel in CHANNELS:
        verdict, _used = _judged(rows, channel, at)
        said = {f: word for f, word in verdict["states"].items() if word != TEST}
        if said:
            out[channel] = said
    return out


def _average(values: list) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known) / len(known), 1) if known else None


def view(db: Session, client_id, at: datetime | None = None) -> dict:
    """Ответ кабинета. format null: анонс собрал сервер, в сравнение форматов он не входит."""
    at = at or now()
    rows = _measured(db, client_id, monday(at) - LOOKBACK)
    names = {t.chat_id: t.chat_username for t in db.scalars(select(TgChannel).where(TgChannel.client_id == client_id))}
    channels = []
    for channel in CHANNELS:
        mine = [r for r in rows if r[0].channel == channel]
        if not mine:
            continue
        verdict, used = _judged(rows, channel, at)
        channels.append({
            "channel": channel, "basis": verdict["basis"],
            "formats": [{"format": f, "state": verdict["states"][f], "posts": len(stats),
                         "visits": _average([s[1] for s in stats]), "views": _average([s[2] for s in stats])}
                        for f in POST_FORMATS for stats in [[s for s in used if s[0] == f]]],
            "posts": [_post(p, f, title, s, names, at) for p, f, title, s in mine[:SHOWN]]})
    return {"channels": channels, "age_days": AGE_DAYS, "min_posts": MIN_POSTS,
            "next": (monday(at) + timedelta(days=7)).date().isoformat()}


def _post(pub, kind, title: str, stat: SocialPostStat | None, names: dict, at: datetime) -> dict:
    url = pub.url
    if pub.channel == "tg" and names.get(pub.target) and (pub.external_id or "").isdigit():
        # адрес с номером канала (pub.url) открывается только участнику
        url = "https://t.me/%s/%s" % (names[pub.target], pub.external_id)
    number = {k: getattr(stat, k, None) for k in ("views", "reactions", "comments", "reposts", "visits")}
    age, days = (at - pub.published_at).days, (_day(at) - _day(pub.published_at)).days
    return {"title": title, "url": url, "day": _day(pub.published_at).isoformat(), "format": kind, **number,
            "waiting": pub.channel in WITH_VIEWS and number["views"] is None and age < AGE_DAYS,
            "visits_waiting": number["visits"] is None and days < AGE_DAYS - 1 + VISITS_LAG}
