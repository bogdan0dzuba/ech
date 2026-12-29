"""Уведомление IndexNow о страницах блогов на поддомене (Issue #39, решение 128, docs/INDEXNOW.md).

Ядро протокола (ключ, проверка пачки, коды ответа): echo_api.indexnow (перенос PR #330, ChatGPT). Здесь подключение:
журнал в PostgreSQL (`DbLedger`, таблица indexnow_submission) и уведомитель `run_once`, который идет после прохода публикатора.

Что уведомляется: только блоги на поддомене (решения 43, 90), потому что файл ключа в корень сайта клиента мы кладем
сами только туда (генератор блога). Сайты клиентов на WordPress и других движках здесь не участвуют.

Условия отправки (все сразу, иначе ничего не уходит):
- включено переменной ECHO_INDEXNOW=1 (по умолчанию выключено, первое включение по слову владельца, решение 98);
- блог включен, владение именем подтверждено, адрес сайта согласован, блог индексируемый (`indexable`), у клиента нет паузы
  публикации;
- версия статьи вышла через публикатор в ЭТОТ блог (`blog_export_map(..., published_only=True)`): статус published, то есть
  живая проверка страницы публикатором прошла (Issue #620; строки awaiting, переданные в блог без страницы, не берутся),
  согласована, не снята;
- страница статьи отвечает 200 по https у самого блога, в ней нет noindex (заголовок и метатег), а файл ключа
  `https://<имя>/<ключ>.txt` отдает ровно ключ;
- база не восстановлена из копии (`restore_guard.outbound_block`, Issue #1811): журнал и вышедшие статьи в копии устарели,
  до решения человека не уходит ничего. Проверяется в начале прохода и еще раз при резерве, прямо перед запросом;
- версия еще не отправлялась: журнал резервирует версию атомарно ДО запроса (повтор того же исхода невозможен).

Независимость: любой сбой здесь не меняет результат публикации; `run_once` не бросает исключений наружу, считает исходы
и не печатает ни адресов, ни ключей, ни исключений сети (только коды и числа).
"""
import os
import random
import secrets
import sys
import time
from collections import Counter
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from echo_api import blog as blog_mod
from echo_api import service_hold, site_probe
from echo_api.indexnow import Change, Reservation, SiteKey, post_indexnow, submit
from echo_api.indexnow import plan as plan_changes
from echo_api.models import Client, ClientBlog, IndexnowSubmission, Site, now
from echo_api.publishing import restore_guard

HOST_PAUSE = timedelta(minutes=10)  # рекомендация Яндекса: не чаще раза в 10 минут; держим для всего имени блога
RETRY_AFTER = {"rate_limited": timedelta(hours=1), "key_pending": timedelta(minutes=15)}
MAX_ATTEMPTS = 3  # попыток на одну версию страницы (первая и не больше двух повторов после 202 или 429)
MAX_LIVE = 20  # страниц блога, которые уходят за один проход; остальное на следующем
MAX_PROBES = 100  # страниц, которые проверяются на открытие за проход: закрытые страницы не занимают очередь у открытых
PAGE_LIMIT = 1024 * 1024
KEY_LIMIT = 1024
RUN_BUDGET = 120.0  # секунд на весь проход по всем блогам: проход идет внутри службы публикатора (TimeoutStartSec 10 минут)


def enabled() -> bool:
    return os.getenv("ECHO_INDEXNOW", "") == "1"


# ---------- журнал ----------


class DbLedger:
    """Ledger ядра для одного клиента и одного имени блога на PostgreSQL. Каждая операция в своей короткой транзакции,
    сеть между reserve и finish идет вне транзакции. Одновременные вызовы на одно имя выстраиваются advisory-замком."""

    def __init__(self, session_factory, client_id, clock=now):
        self._sf = session_factory
        self._client_id = client_id
        self._clock = clock

    def reserve(self, site: SiteKey, changes: tuple[Change, ...]) -> Reservation | None:
        t = self._clock()
        ticket = secrets.token_hex(8)
        chosen = []
        with self._sf() as db, db.begin():
            if restore_guard.outbound_block(db) is not None:  # запрет включили во время прохода
                return None
            db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("indexnow:" + site.host, 0))))
            last = db.scalar(select(func.max(IndexnowSubmission.reserved_at)).where(
                IndexnowSubmission.client_id == self._client_id, IndexnowSubmission.host == site.host))
            if last is not None and t - last < HOST_PAUSE:
                return None
            for change in changes:
                key = (IndexnowSubmission.client_id == self._client_id, IndexnowSubmission.host == site.host,
                       IndexnowSubmission.url == change.url, IndexnowSubmission.sha256 == change.sha256)
                created = db.execute(
                    pg_insert(IndexnowSubmission).values(
                        client_id=self._client_id, host=site.host, url=change.url, sha256=change.sha256,
                        status="reserved", attempts=1, ticket=ticket, reserved_at=t)
                    .on_conflict_do_nothing(constraint="uq_indexnow_version").returning(IndexnowSubmission.id)).first()
                if created is None:
                    # версия уже есть: повторяются только 202 и 429, после паузы и не больше MAX_ATTEMPTS попыток
                    created = db.execute(
                        update(IndexnowSubmission)
                        .where(*key, IndexnowSubmission.status.in_(tuple(RETRY_AFTER)),
                               IndexnowSubmission.attempts < MAX_ATTEMPTS, IndexnowSubmission.next_try_at <= t)
                        .values(status="reserved", attempts=IndexnowSubmission.attempts + 1, ticket=ticket,
                                reserved_at=t, finished_at=None, http_status=None, next_try_at=None)
                        .returning(IndexnowSubmission.id)).first()
                if created is not None:
                    chosen.append(change)
        return Reservation(ticket, tuple(chosen)) if chosen else None

    def finish(self, reservation: Reservation, outcome: str, status: int | None) -> None:
        t = self._clock()
        retry = RETRY_AFTER.get(outcome)
        with self._sf() as db, db.begin():
            # только строки своей попытки: новая попытка с другим ticket не затирается запоздавшим итогом
            db.execute(update(IndexnowSubmission).where(
                IndexnowSubmission.client_id == self._client_id, IndexnowSubmission.ticket == reservation.ticket,
                IndexnowSubmission.status == "reserved")
                .values(status=outcome, http_status=status, finished_at=t, next_try_at=t + retry if retry else None))


# ---------- проверка страниц блога ----------


def make_fetcher(host: str):
    """Запрос только к самому блогу: без переходов, только https, адрес проверяет Fetcher (внутренние адреса запрещены,
    собственный адрес сервера разрешен только с этим подтвержденным именем)."""
    def fetch(url: str, limit: int):
        return site_probe.Fetcher(allowed_hosts=frozenset({host}), own_hosts=frozenset({host})).get(url, limit, follow=False)
    return fetch


def _noindex(response) -> bool:
    values = list(response.header("x-robots-tag"))
    for name, content in site_probe.parse_meta(response.text).metas:
        if name in ("robots", "yandex", "googlebot", "googlebot-news"):
            values.append(content)
    return any(site_probe._is_noindex(v) for v in values)


def key_file_ok(fetch, host: str, key: str) -> bool:
    try:
        response = fetch("https://%s/%s.txt" % (host, key), KEY_LIMIT)
    except site_probe.ProbeError:
        return False
    return response.status == 200 and not response.truncated and response.text.strip() == key


def page_live(fetch, url: str) -> bool:
    try:
        response = fetch(url, PAGE_LIMIT)
    except site_probe.ProbeError:
        return False
    return response.status == 200 and not _noindex(response)


# ---------- уведомитель ----------


def _candidates(db, client_id, host: str, approved: dict, t) -> list[Change]:
    """Версии вышедших статей, которым еще можно отправить уведомление (нет строки журнала или она ждет повтора)."""
    changes = [Change("https://%s/%s/" % (host, slug), sha) for slug, sha in sorted(approved.items())]
    if not changes:
        return []
    rows = {(r.url, r.sha256): r for r in db.scalars(select(IndexnowSubmission).where(
        IndexnowSubmission.client_id == client_id, IndexnowSubmission.host == host,
        IndexnowSubmission.url.in_([c.url for c in changes])))}
    out = []
    for change in changes:
        row = rows.get((change.url, change.sha256))
        if row is None or (row.status in RETRY_AFTER and row.attempts < MAX_ATTEMPTS
                           and row.next_try_at is not None and row.next_try_at <= t):
            out.append(change)
    return out


def notify_blog(session_factory, blog_id, counts: Counter, *, fetcher=make_fetcher, send=post_indexnow, clock=now,
                over=lambda: False) -> None:
    """over(): общий срок прохода истек; проверяется перед каждым запросом к блогу, остаток уходит на следующий проход."""
    t = clock()
    with session_factory() as db:
        blog = db.get(ClientBlog, blog_id)
        if blog is None or not blog.enabled or blog.verified_at is None or not blog.indexable:
            counts["skip_blog"] += 1
            return
        client = db.get(Client, blog.client_id)
        if client is None or client.publishing_paused_at is not None:
            counts["paused"] += 1
            return
        if service_hold.service_hold(db, client.id, t) is not None:  # заявка на удаление, статус клиента (#627)
            counts["service_hold"] += 1
            return
        if blog_mod.issues(blog, db.scalar(select(Site).where(Site.client_id == client.id))):
            counts["blocked"] += 1
            return
        if blog.dns_status == "problem":
            counts["dns_problem"] += 1  # имя ведет не к нам: к нему не ходим, пока проверка DNS не скажет «порядок»
            return
        if not blog.indexnow_key:
            # блог создан до IndexNow: ключ выдается условной записью (параллельная смена имени ключ не затирает), файл
            # появится после ближайшей доставки блога
            db.execute(update(ClientBlog).where(ClientBlog.id == blog.id, ClientBlog.host == blog.host,
                                                ClientBlog.indexnow_key.is_(None))
                       .values(indexnow_key=blog_mod.new_indexnow_key()))
            db.commit()
            counts["key_issued"] += 1
            return
        client_id, host, key = client.id, blog.host, blog.indexnow_key
        from echo_api.publishing.publisher import blog_export_map

        pending = _candidates(db, client_id, host, blog_export_map(db, client_id, host, published_only=True), t)
        last = db.scalar(select(func.max(IndexnowSubmission.reserved_at)).where(
            IndexnowSubmission.client_id == client_id, IndexnowSubmission.host == host))
    if not pending:
        counts["nothing_new"] += 1
        return
    if last is not None and t - last < HOST_PAUSE:
        counts["held"] += 1  # пауза имени: страницы не опрашиваются, пока отправка все равно невозможна
        return
    try:
        site = SiteKey(host, key)
    except ValueError:
        counts["bad_key"] += 1
        return
    fetch = fetcher(host)
    if over():
        counts["budget"] += 1
        return
    if not key_file_ok(fetch, host, key):
        counts["key_file_missing"] += 1  # блог еще не выложен с ключом: повторится на следующем проходе
        return
    live = []
    for probes, change in enumerate(pending):
        if len(live) >= MAX_LIVE or probes >= MAX_PROBES:
            break
        if over():
            counts["budget"] += 1
            break
        try:
            plan_changes(site, [change])
        except ValueError:
            counts["bad_url"] += 1
            continue
        if page_live(fetch, change.url):
            live.append(change)
        else:
            counts["page_not_live"] += 1
    if not live:
        return
    receipts = submit(site, live, DbLedger(session_factory, client_id, clock), verified=True, send=send)
    if not receipts:
        counts["held"] += 1  # пауза имени, чужая попытка или уже зарезервировано
    for receipt in receipts:
        counts["sent_%s" % receipt.outcome] += receipt.count


def run_once(session_factory, *, fetcher=make_fetcher, send=post_indexnow, clock=now, budget=RUN_BUDGET,
             monotonic=time.monotonic) -> Counter:
    """Один проход по всем блогам. Выключено (ECHO_INDEXNOW не 1): пустой итог. Исключения наружу не выходят.

    Общий срок budget секунд: проверяется перед каждым блогом и перед каждым запросом к блогу, один запрос не дольше
    срока Fetcher (25 секунд), отправка не дольше 15 секунд; остаток блогов и страниц идет на следующий проход. Блоги
    берутся в случайном порядке, чтобы медленный блог не закрывал очередь остальным."""
    deadline = monotonic() + budget
    over = lambda: monotonic() >= deadline  # noqa: E731
    counts: Counter = Counter()
    if not enabled():
        counts["disabled"] += 1
        return counts
    try:
        with session_factory() as db:
            if restore_guard.outbound_block(db) is not None:
                counts["restore_hold"] += 1
                return counts
            ids = db.scalars(select(ClientBlog.id).where(
                ClientBlog.enabled.is_(True), ClientBlog.verified_at.is_not(None),
                ClientBlog.indexable.is_(True)).order_by(ClientBlog.id)).all()
    except Exception:  # noqa: BLE001 - уведомление независимо от публикации
        counts["error_list"] += 1
        return counts
    random.shuffle(ids)
    for n, blog_id in enumerate(ids):
        if over():
            counts["budget_blogs_left"] += len(ids) - n
            break
        try:
            notify_blog(session_factory, blog_id, counts, fetcher=fetcher, send=send, clock=clock, over=over)
        except Exception:  # noqa: BLE001 - исключение может содержать адреса и ключ: считаем, не печатаем
            counts["error_blog"] += 1
    return counts


def main(argv=None) -> int:
    """python -m echo_api.indexnow_service run: один проход, печатает счетчики. Код 0 всегда, кроме неверных аргументов (2)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv != ["run"]:
        print("использование: python -m echo_api.indexnow_service run", file=sys.stderr)
        return 2
    from echo_api.database import session_factory

    for name, n in sorted(run_once(session_factory()).items()):
        print("indexnow_%s %d" % (name, n))
    return 0


if __name__ == "__main__":
    sys.exit(main())
