"""Запуск и хранение плана оптимизации сайта клиента (Issue #364, решение 96). Сайт только читается.

Что делает запуск: проба сайта (site_probe, только введенный сайт с www и без), обход страниц (audit_crawl, режим detail:
те же пределы, пауза и robots.txt, что у бесплатного аудита), числа подключенных источников («Здоровье сайта»), сборка
плана (site_plan). Проверка делается по сохраненному адресу сайта клиента, а не по адресу из запроса: адрес в запросе
не принимается, поэтому запросить чужой или внутренний адрес через этот маршрут нельзя; защита от SSRF та же, что в
пробе (публичные адреса, проверка на каждом переходе, чужой хост не запрашивается).

Нагрузка на сайт клиента и на сервер (AGENTS.md: не усилитель запросов):
- не чаще раза в PLAN_INTERVAL секунд на клиента (от конца прошлого запуска; смена адреса сайта лимит не снимает: иначе переключением адреса сайт можно проверять без перерыва);
- один запуск на домен за раз (блокировка в базе между процессами, замок домена между потоками вместе с бесплатным аудитом);
- не больше WORKERS обходов одновременно в процессе, очередь не длиннее MAX_PENDING (дальше 503 busy);
- запуск, который идет дольше STALE_SECONDS, считается оборванным (служба перезапускалась) и слот освобождается.
"""
import logging
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, null, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import (
    audit_crawl,
    audit_service,
    company_extract,
    company_profile_service,
    config,
    job_health,
    service_hold,
    site_edit,
    site_health,
    site_index,
    site_index_service,
    site_plan,
    site_plan_changes,
    site_probe,
    work_access,
)
from echo_api.database import session_factory
from echo_api.models import Article, Publication, Site, SitePlan, SiteProbe
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.site_plan")

LOCK_KEY = 364_001  # первый ключ advisory-блокировки (55_001, 110_001, 55_202 заняты другими модулями)
PLAN_INTERVAL = 600  # секунд между запусками одного клиента, от конца прошлого запуска
STALE_SECONDS = 720  # дольше запуск считается оборванным: проба ~25 с, обход до ~110 с, ожидание замка домена до 60 с, очередь
INTERRUPT_RETRIES = 2  # сколько раз сам повторяем первую диагностику, оборванную без результата (служба упала во время обхода)
# Проверка закончилась «нет данных» (сайт не открылся, robots.txt не ответил): сервер повторяет ее сам, паузы растут, чтобы
# не стучаться в лежащий сайт. Пауза считается от начала прошлого запуска. После последней повтор только кнопкой.
RETRY_HOURS = (1, 3, 12, 24, 24, 24, 24)
WORKERS = 2
MAX_PENDING = 6  # ждущих и идущих запусков в процессе
HOST_RETRY = 30  # что отвечаем, если сайт этого домена уже проверяется другим клиентом


class Tools:
    """Сеть запуска: проба и обход. В тестах подменяется зависимостью get_tools, в бою это настоящие функции."""

    @staticmethod
    def probe(url: str) -> dict:
        return site_probe.probe(url, same_site_only=True)

    @staticmethod
    def crawl(result: dict, profile: bool = False, exclude_paths=None) -> dict:
        """profile=True (запуск извлечения «О компании», решение 935): порядок обхода company_extract.profile_order и
        захват текста страниц в crawl["captures"] (план docs/COMPANY-PROFILE.md, раздел 4.1). Когда передавать
        profile=True, решает пакет П2 (запуск извлечения company_profile_service.begin_run), не этот модуль.
        exclude_paths (Issue #970, решение 982): исключаемые пути обхода, передаются только если заданы."""
        extra = {"order": company_extract.profile_order, "capture": "profile"} if profile else {}
        if exclude_paths:
            extra["exclude_paths"] = exclude_paths
        return audit_crawl.crawl(result, detail=True, **extra)

    @staticmethod
    def reader(home_host: str, scheme: str):
        """Чтение адресов индекса страниц (Issue #624): тот же Fetcher, что у обхода, только свой сайт."""
        return site_index.Reader(audit_crawl.default_fetch(home_host), scheme, home_host)

    @staticmethod
    def index_runner():
        return site_index_service.get_runner()


def get_tools() -> Tools:
    return Tools()


class Runner:
    """Потоки запусков: WORKERS одновременно, остальные ждут. Потерянное при перезапуске освобождается по STALE_SECONDS."""

    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="site-plan")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


class InlineRunner:
    """Для тестов: выполняет сразу."""

    def submit(self, fn) -> None:
        fn()


_runner = Runner()
_slots = threading.BoundedSemaphore(MAX_PENDING)


def get_runner():
    return _runner


def try_acquire() -> bool:
    """Общий потолок запусков процесса: занимается до запроса к базе, освобождается по концу запуска."""
    return _slots.acquire(blocking=False)


def release() -> None:
    _slots.release()


class Claim:
    """kind: run (идти на сайт, slot нужен для store), running (этот клиент уже запущен), limited (рано: retry_after секунд)."""

    def __init__(self, kind: str, slot=None, retry_after: int = 0):
        self.kind, self.slot, self.retry_after = kind, slot, retry_after


def _fresh(column, seconds: int):
    return column > func.now() - text("interval '%d seconds'" % seconds)


def claim(db: Session, client_id, host: str, url: str, *, auto: bool = False) -> Claim:
    """Занять запуск под блокировкой домена: свой запуск уже идет, рано по интервалу или домен проверяет другой клиент.
    auto: запускает сервер, а не человек; только такие запуски тратят повторы после «нет данных» (№1206)."""
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext(host))))
    own = db.scalar(select(SitePlan).where(SitePlan.client_id == client_id).with_for_update()
                    .execution_options(populate_existing=True))
    if own is not None and own.running and db.scalar(select(_fresh(SitePlan.started_at, STALE_SECONDS))
                                                      .where(SitePlan.client_id == client_id)):
        db.rollback()
        return Claim("running")
    if own is not None and own.finished_at is not None:
        left = db.scalar(select(func.extract("epoch", SitePlan.finished_at + text("interval '%d seconds'" % PLAN_INTERVAL)
                                             - func.now())).where(SitePlan.client_id == client_id))
        if left is not None and left > 0:
            db.rollback()
            return Claim("limited", retry_after=int(left) + 1)
    busy = db.scalar(select(SitePlan.client_id).where(
        SitePlan.host == host, SitePlan.client_id != client_id, SitePlan.running.is_(True),
        _fresh(SitePlan.started_at, STALE_SECONDS)).limit(1))
    if busy is not None:
        db.rollback()
        return Claim("limited", retry_after=HOST_RETRY)
    values = {"host": host, "site_url": url, "started_at": func.now(), "running": True}
    if own is not None and own.running and own.site_url == url and _first_result(own_result(own.result, url)):
        # снова берем оборванную первую диагностику: считаем обрывы подряд, чтобы обход, роняющий службу, не повторялся
        # без конца (решение 958, хвост приемки). Метка лежит в result до конца запуска, store ее заменит.
        tries = interrupted(own.result) + 1
        values["result"] = interrupted_plan(url, tries)
        if tries >= INTERRUPT_RETRIES:
            log.warning("первая диагностика прерывалась %d раз подряд, автоповтор после следующего обрыва остановлен", tries)
    elif own is not None and own.site_url != url and interrupted(own.result) > 0:
        values["result"] = null()  # метка обрывов прежнего адреса новому не переходит; SQL NULL, а не JSON null
    elif auto and own is not None and own.site_url == url and own.result and failed_result(own_result(own.result, url)):
        # повтор после «нет данных» считаем при взятии, а не по итогу: обход, роняющий службу, тоже тратит попытку.
        # Нажатия не считаем: человек чинит сайт и проверяет его кнопкой, автоповтор ему еще понадобится
        values["result"] = {**own.result, "retries": retries(own.result) + 1}
    slot = db.scalar(
        insert(SitePlan).values(client_id=client_id, **values)
        .on_conflict_do_update(index_elements=[SitePlan.client_id], set_=values)
        .returning(SitePlan.started_at))
    db.commit()  # блокировка домена снята
    return Claim("run", slot=slot)


def store(db: Session, client_id, slot, plan: dict) -> bool:
    """Записать результат, только если слот все еще наш (позже занявший слот не затирается). False: слот уже не наш."""
    done = db.execute(update(SitePlan).where(SitePlan.client_id == client_id, SitePlan.started_at == slot)
                      .values(result=plan, finished_at=func.now(), running=False)).rowcount
    db.commit()
    return bool(done)


def failed_keeping_baseline(db: Session, client_id, plan: dict) -> dict:
    """Неудавшийся запуск (результат не записан, очередь не приняла работу): прежний полный срез переносится дальше, иначе
    следующий полный прогон написал бы «первый полный прогон» (решение 982, п. 7). Сбой чтения среза план не ломает."""
    try:
        previous = db.scalar(select(SitePlan.result).where(SitePlan.client_id == client_id))
        keep_retries(plan, previous)
        site_plan_changes.attach(plan, previous)
    except Exception:  # noqa: BLE001
        db.rollback()
        log.warning("план оптимизации: прежний срез не перенесен (%s)", type(sys.exc_info()[1]).__name__)
    return plan


def published_articles(db: Session, client_id) -> list:
    """Вышедшие статьи Echo AI этого клиента на его сайте (канал site, опубликованные, не снятые): основа проверки «статья без
    входящих ссылок» (Issue #971). Только свой client_id и у публикации, и у статьи. Новые первыми, не больше 200."""
    rows = db.execute(
        select(Article.id, Article.title, Publication.url)
        .join(Publication, Publication.article_id == Article.id)
        .where(Article.client_id == client_id, Publication.client_id == client_id, Publication.channel == "site",
               Publication.status == "published", Publication.url.is_not(None), Article.withdrawn_at.is_(None))
        .order_by(Publication.published_at.desc().nulls_last(), Article.id).limit(200)).all()
    return [{"id": str(i), "title": t, "url": u} for i, t, u in rows]


def run_job(client_id, slot, url: str, host: str, engine: str, tools, profile_run=None) -> None:
    """Сам запуск (в потоке). Не бросает исключений: сбой превращается в честное «нет данных» с причиной простыми словами.
    Слот процесса освобождается здесь. profile_run: запуск извлечения «О компании» (решение 935, company_profile_service)
    в том же обходе; его сбой план не роняет, а оборванный запуск закрывается статусом failed."""
    profile_done = profile_run is None
    try:
        # Между очередью и началом обхода оплата могла быть аннулирована.
        if work_access.enforcing():
            with session_factory()() as db:
                if not work_access.allows(db, client_id, "diagnostics"):
                    row = db.scalar(select(SitePlan).where(SitePlan.client_id == client_id,
                                                           SitePlan.started_at == slot).with_for_update())
                    if row is not None:
                        if _first_result(row.result) and row.finished_at is None:
                            db.delete(row)  # пустой слот без результата, после оплаты досылка подберет сайт
                        else:
                            row.running = False
                            if isinstance(row.result, dict) and row.result.get("site_url"):
                                row.site_url = row.result["site_url"]
                        db.commit()
                    return
        if profile_run is not None:
            company_profile_service.mark_running(profile_run)
        plan = None
        probe = crawl = None
        try:
            probe = tools.probe(url)
            crawl = None
            if isinstance(probe, dict) and probe.get("status") == "ok":
                lock = audit_service._domain_lock(host)
                if lock.acquire(timeout=audit_service.CRAWL_LOCK_WAIT):
                    try:
                        crawl = tools.crawl(probe, profile=True) if profile_run is not None else tools.crawl(probe)
                    finally:
                        lock.release()
                else:
                    crawl = {"status": "no_data", "reason": "сайт сейчас проверяется другим запуском, повторите позже", "pages": []}
            health = None
            try:
                with session_factory()() as db:
                    health = site_health.build(db, client_id)
            except Exception:  # noqa: BLE001 - числа источников необязательны: без них «нет данных»
                log.warning("план оптимизации: здоровье сайта не собрано (%s)", type(sys.exc_info()[1]).__name__)
            articles = None
            try:
                with session_factory()() as db:
                    articles = published_articles(db, client_id)
            except Exception:  # noqa: BLE001 - без списка статей проверка «статья без входящих ссылок» дает «нет данных»
                log.warning("план оптимизации: вышедшие статьи не прочитаны (%s)", type(sys.exc_info()[1]).__name__)
            plan = site_plan.build(probe, crawl, engine=engine, site_url=url, health=health, articles=articles)
        except Exception:  # noqa: BLE001 - причину в ответ не отдаем, в журнал только тип ошибки
            log.warning("план оптимизации не собран (%s)", type(sys.exc_info()[1]).__name__)
            plan = site_plan.failed(url, "Внутренняя ошибка проверки, повторите позже")
        stored = False
        try:
            with session_factory()() as db:
                # сравнение с прошлым полным прогоном (Issue #970): «исправлено», «новое», «осталось»; неполный прогон
                # не сравнивается и прежний полный срез переносит дальше. Сбой сравнения план не ломает
                try:
                    previous = db.scalar(select(SitePlan.result).where(SitePlan.client_id == client_id))
                    keep_retries(plan, previous)
                    site_plan_changes.attach(plan, previous)
                except Exception:  # noqa: BLE001
                    log.warning("план оптимизации: сравнение прогонов не собрано (%s)", type(sys.exc_info()[1]).__name__)
                stored = store(db, client_id, slot, plan)
        except Exception:  # noqa: BLE001 - результат не лег в базу: пишем честное «нет данных», проверка не остается «идущей»
            log.warning("план оптимизации: результат не записан, пишу «нет данных» (%s)", type(sys.exc_info()[1]).__name__)
            with session_factory()() as db:
                store(db, client_id, slot, failed_keeping_baseline(
                    db, client_id, site_plan.failed(url, "Результат проверки не удалось сохранить, повторите позже")))
        if profile_run is not None:
            profile_done = True
            company_profile_service.after_crawl(client_id, profile_run, probe, crawl, tools)  # не бросает
        if stored and isinstance(plan, dict) and plan.get("status") == "ok":
            # индекс страниц для стратегии (Issue #624): список адресов и дочитывание отдельным проходом
            site_index_service.after_plan(client_id, url, probe, crawl, tools)
    except Exception:  # noqa: BLE001 - последняя страховка потока: слот освободит STALE_SECONDS
        log.warning("план оптимизации: результат не записан (%s)", type(sys.exc_info()[1]).__name__)
    finally:
        if not profile_done:
            company_profile_service.finish(profile_run, "failed", "internal")
        release()


def start(db: Session, client_id, site: Site, tools, runner, *, trigger: str = "site_saved", requested_by=None,
          auto: bool = False) -> Claim:
    """Занять запуск и отдать работу потоку. Слот процесса (try_acquire) занят вызывающим; release здесь, если запуск не пошел.
    Для клиента в выключателе «О компании» тот же запуск ведет извлечение сведений (trigger: site_saved, start, refresh;
    company_profile_service.begin_run решает, нужен ли новый запуск извлечения)."""
    try:
        if not work_access.allows(db, client_id, "diagnostics"):
            release()
            return Claim("unavailable")
        host = host_of(site.url)
        c = claim(db, client_id, host, site.url, auto=auto)
    except Exception:
        release()
        raise
    if c.kind != "run":
        release()
        return c
    url, engine = site.url, site.engine  # потоку только значения: сбой begin_run сбрасывает site в сеансе запроса
    profile_run = company_profile_service.begin_run(db, client_id, site, trigger, requested_by)  # не бросает
    try:
        runner.submit(lambda: run_job(client_id, c.slot, url, host, engine, tools, profile_run))
    except Exception:  # noqa: BLE001 - пул не принял работу: слот освобождается, запуск не остается «идущим»
        release()
        if profile_run is not None:
            company_profile_service.finish(profile_run, "failed", "internal")
        store(db, client_id, c.slot, failed_keeping_baseline(
            db, client_id, site_plan.failed(site.url, "Запуск не удалось поставить в очередь, повторите позже")))
    return c


def own_result(result, url: str | None):
    """Итог запуска именно этого адреса или None (Issue #983). После смены адреса в строке до конца нового запуска лежит
    итог прежнего адреса (его видно как устаревший); своим для нового адреса он не считается, иначе обрыв нового запуска
    выдал бы прежний итог за новый. План без site_url (старый формат) считается своим."""
    if not isinstance(result, dict):
        return None
    return result if result.get("site_url") in (None, url) else None


def interrupted(result) -> int:
    """Сколько раз подряд обрывалась первая диагностика (метка в result, решение 958); 0, если метки нет."""
    if isinstance(result, dict) and isinstance(result.get("interrupted"), int) and not isinstance(result.get("interrupted"), bool):
        return result["interrupted"]
    return 0


def in_progress(row: SitePlan) -> bool:
    """Запуск идет прямо сейчас, а не оборван (то же, что running в view)."""
    started = row.started_at if row.started_at.tzinfo else row.started_at.replace(tzinfo=UTC)
    return row.running and datetime.now(UTC) - started < timedelta(seconds=STALE_SECONDS)


def _first_result(result) -> bool:
    """В строке нет настоящего результата: первая диагностика еще ни разу не закончилась (пусто или только метка обрывов)."""
    return result is None or interrupted(result) > 0


def retry_left(result) -> bool:
    """Оборванную первую диагностику с таким result сервер еще повторит сам: результата нет или обрывов меньше предела."""
    return result is None or 0 < interrupted(result) < INTERRUPT_RETRIES


def interrupted_plan(url: str, tries: int) -> dict:
    """Метка обрывов: «нет данных» с причиной простыми словами. Пока идет повтор, экран показывает «идет проверка»; если
    повтор тоже оборвется, клиент видит эту причину, а после предела автоповтор не ставится, остается кнопка."""
    if tries < INTERRUPT_RETRIES:
        reason = "Прошлая проверка сайта прервалась, повторим ее автоматически"
    else:
        reason = "Проверка сайта несколько раз подряд прервалась. Запустите ее заново кнопкой или напишите нам"
    plan = site_plan.failed(url, reason)
    plan["interrupted"] = tries
    return plan


def failed_result(result) -> bool:
    """Проверка закончилась «нет данных». Метка обрывов (interrupted) сюда не входит: у нее свой предел."""
    return isinstance(result, dict) and result.get("status") == "no_data" and interrupted(result) == 0


def address_missing(db: Session, row: SitePlan | None, site: Site | None) -> bool:
    """Проверка нынешнего адреса не нашла такого сайта (имя не находится). Тогда нужен верный адрес, его знает клиент.
    Сайт с тех пор открылся нашей пробой: адрес верный, даже если проверку заново еще не запускали."""
    if row is None or site is None or row.site_url != site.url:
        return False
    own = own_result(row.result, site.url)
    if not (failed_result(own) and str(own.get("reason") or "").startswith(site_probe.DNS_MISSING)):
        return False
    later = db.execute(select(SiteProbe.host, SiteProbe.result).where(
        SiteProbe.client_id == row.client_id, SiteProbe.result_at > (row.finished_at or row.started_at)))
    return not any((result or {}).get("status") == "ok" and host_of(host) == host_of(site.url)
                   for host, result in later)


def retries(result) -> int:
    """Сколько раз подряд проверку повторяли после «нет данных»."""
    n = result.get("retries") if isinstance(result, dict) else None
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def keep_retries(plan, previous) -> None:
    """Новый «нет данных» того же адреса продолжает счет повторов; удачная проверка и новый адрес начинают его заново."""
    if failed_result(plan) and failed_result(own_result(previous, plan.get("site_url"))) and retries(previous):
        plan["retries"] = retries(previous)


def retry_at(row: SitePlan | None, site: Site | None) -> datetime | None:
    """Когда сервер сам повторит проверку, закончившуюся «нет данных»; None: повторять нечего или попытки кончились.
    То же правило, что в _retry_due. Время в прошлом значит «ближайшим проходом»."""
    if row is None or site is None or row.site_url != site.url or not failed_result(own_result(row.result, site.url)):
        return None
    n = retries(row.result)
    if n >= len(RETRY_HOURS):
        return None
    started = row.started_at if row.started_at.tzinfo else row.started_at.replace(tzinfo=UTC)
    return started + timedelta(hours=RETRY_HOURS[n])


def promised_retry(db: Session, client_id, row: SitePlan | None, site: Site | None) -> datetime | None:
    """retry_at, если досылка этого клиента правда возьмет: она включена, работа не остановлена и оплачена."""
    if not (config.get_settings().site_auto_plan and sweep_on()):
        return None
    again = retry_at(row, site)
    if again is None or service_hold.is_held(db, client_id, service_hold.FULL):
        return None
    return again if not work_access.enforcing() or work_access.allows(db, client_id, "diagnostics") else None


def _retry_due():
    """SQL-условие «пора повторить проверку, закончившуюся «нет данных»» (retry_at наступило). Самая короткая пауза дольше
    STALE_SECONDS, поэтому идущая проверка сюда не попадает, а оборванный повтор попадает."""
    n = func.coalesce(SitePlan.result["retries"].as_integer(), 0)
    pause = case(*((n == i, text("interval '%d hours'" % h)) for i, h in enumerate(RETRY_HOURS)))  # дальше NULL: не пора
    own = func.coalesce(SitePlan.result["site_url"].as_string(), SitePlan.site_url) == SitePlan.site_url  # own_result
    return func.coalesce((SitePlan.result["status"].as_string() == "no_data") & own
                         & (func.coalesce(SitePlan.result["interrupted"].as_integer(), 0) == 0)
                         & (SitePlan.started_at < func.now() - pause), False)


def _orphan():
    """SQL-условие «запуск оборван без результата»: служба перезапускалась во время проверки (решение 958), строка
    осталась running без result дольше STALE_SECONDS. Такой запуск снова ждет, как незапущенный, но не больше
    INTERRUPT_RETRIES повторов подряд (метка interrupted в result): обход, который роняет службу, не повторяется без конца.
    Итог прежнего адреса (после смены адреса) результатом этого запуска не считается (Issue #983)."""
    marks = SitePlan.result["interrupted"].as_integer()
    foreign = func.coalesce(SitePlan.result["site_url"].as_string(), SitePlan.site_url) != SitePlan.site_url  # #983
    return ((SitePlan.running.is_(True)) & ~_fresh(SitePlan.started_at, STALE_SECONDS)
            & ((SitePlan.result.is_(None)) | (func.jsonb_typeof(SitePlan.result) == "null") | foreign
               | ((marks > 0) & (marks < INTERRUPT_RETRIES))))


def _profile_due(db: Session, client_id, site: Site) -> bool:
    """«О компании» (решение 935): нет запуска извлечения для текущего хоста сайта. Пока сама проверка сайта закончилась
    «нет данных», извлекать не из чего: ее повторяет расписание RETRY_HOURS и ведет извлечение тем же запуском, а свой
    повтор извлечения раз в 6 часов тратил бы попытки раньше времени и не кончался бы (решение 1518)."""
    if not company_profile_service.needs_run(db, client_id, site):
        return False
    row = db.get(SitePlan, client_id)
    return row is None or row.site_url != site.url or not failed_result(own_result(row.result, site.url))


def waiting(db: Session, client_id, site: Site | None) -> bool:
    """Проверку этого адреса пора поставить: строки плана нет, она относится к другому адресу, запуск оборван без
    результата (решение 958) или закончился «нет данных» и пауза перед повтором прошла (решение 1518, retry_at)."""
    if site is None:
        return False
    row = db.execute(select(SitePlan.site_url, _orphan() | _retry_due()).where(SitePlan.client_id == client_id)).first()
    return row is None or row[0] != site.url or bool(row[1]) or _profile_due(db, client_id, site)


def auto_start(db: Session, client_id, site: Site | None, tools, runner, *, trigger: str = "site_saved",
               requested_by=None) -> Claim | None:
    """Автозапуск первой диагностики после сохранения сайта (Issue #439). Те же лимит, замок домена и потолок процесса, что у
    кнопки, их автозапуск не обходит. Возвращает None, если запускать нечего (сайта нет, адрес проверен или повтор рано),
    иначе Claim: run (запущено), running (уже идет), limited (рано или домен занят: retry_after секунд). Занятость процесса
    дает Claim("limited", retry_after=HOST_RETRY): запуск не теряется, он остается «ожидающим» (waiting) до следующей попытки."""
    if not waiting(db, client_id, site):
        return None
    if not try_acquire():
        return Claim("limited", retry_after=HOST_RETRY)
    return start(db, client_id, site, tools, runner, trigger=trigger, requested_by=requested_by, auto=True)


def after_save(db: Session, client_id, tools, runner, settings) -> None:
    """Вызывается после сохранения сайта (put_site, новый проект с сайтом). Сбой автозапуска сохранение не ломает:
    запуск остается «ожидающим» (waiting), кабинет повторит его сам, пока диагностика этого адреса не запущена."""
    if not settings.site_auto_plan:
        return
    try:
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        auto_start(db, client_id, site, tools, runner)
    except Exception:  # noqa: BLE001 - сохранение сайта важнее первой диагностики
        db.rollback()
        log.warning("автозапуск диагностики не поставлен (%s)", type(sys.exc_info()[1]).__name__)


SWEEP_INTERVAL = 300  # секунд между проходами досылки (решение 958)
SWEEP_FIRST = 60  # первый проход после запуска службы: выкат не должен совпасть с пачкой обходов
SWEEP_BATCH = 20  # клиентов за проход; остальных возьмет следующий проход
SWEEP_RUNS = WORKERS  # запусков за проход: остальные слоты процесса (MAX_PENDING) остаются кнопке владельца
_sweeper_lock = threading.Lock()
_sweeper: threading.Thread | None = None


def waiting_ids(db: Session, limit: int = SWEEP_BATCH) -> list:
    """Клиенты, у которых первая диагностика сохраненного адреса еще не запускалась (waiting): строки плана нет, она
    относится к другому адресу или запуск оборван без результата; за ними те, у кого проверка закончилась «нет данных» и
    пришло время повтора (_retry_due): лежащие сайты не задерживают новых клиентов. Полностью остановленные (service_hold FULL: удаление,
    отключенный сайт) не берутся. Сначала те, у кого строки нет, затем по давности прошлого запуска: клиент, которого
    проход взял и не смог запустить (рано, домен занят), не держит голову очереди вечно. Оставшиеся места
    доступны сайтам с готовой диагностикой, для которых еще нужна подготовка профиля компании."""
    q = (select(Site.client_id).outerjoin(SitePlan, SitePlan.client_id == Site.client_id)
         .where((SitePlan.client_id.is_(None)) | (SitePlan.site_url != Site.url) | _orphan() | _retry_due(),
                service_hold.not_held(Site.client_id, service_hold.FULL))
         .order_by(case((_retry_due() & (SitePlan.site_url == Site.url), 1), else_=0),
                   SitePlan.started_at.asc().nulls_first(), Site.client_id))
    enforcing = work_access.enforcing()
    if not enforcing:
        result = list(db.scalars(q.limit(limit)))
    else:
        # Неоплаченные сайты в начале очереди не должны вытеснять оплаченные из первых limit мест.
        result = []
        for cid in db.scalars(q.execution_options(yield_per=SWEEP_BATCH)):
            if len(result) >= limit:
                break
            if work_access.allows(db, cid, "diagnostics"):
                result.append(cid)
    if len(result) >= limit:
        return result
    # Включение профиля для уже проверенного сайта не меняет строку плана.
    # Такие сайты тоже должны попасть в досылку без обращения клиента к API.
    mode = config.get_settings().company_profile
    if mode == "off":
        return result
    sites = select(Site).where(service_hold.not_held(Site.client_id, service_hold.FULL))
    if mode.startswith("clients:"):
        ids = [uuid.UUID(value) for value in mode[len("clients:"):].split(",")]
        sites = sites.where(Site.client_id.in_(ids))
    if result:
        sites = sites.where(Site.client_id.not_in(result))
    for site in db.scalars(sites.order_by(Site.client_id).execution_options(yield_per=SWEEP_BATCH)):
        if len(result) >= limit:
            break
        if ((not enforcing or work_access.allows(db, site.client_id, "diagnostics"))
                and _profile_due(db, site.client_id, site)):
            result.append(site.client_id)
    return result


def sweep_once(tools=None, runner=None, factory=None, limit: int = SWEEP_BATCH) -> dict:
    """Один проход досылки (решение 958): повторяет неудачную проверку (решение 1518) и ставит первую клиентам, у которых автозапуск при сохранении сайта
    не прошел (процесс был занят, сбой, служба перезапускалась), чтобы анализ начинался без возврата клиента в кабинет.
    Те же лимиты, что у кнопки и автозапуска: PLAN_INTERVAL, замок домена, потолок процесса. Процесс занят: проход
    кончается, остальные ждут следующего; больше SWEEP_RUNS запусков за проход не ставится. Возвращает счетчики исходов (в журнал без адресов и имен)."""
    tools = tools or get_tools()
    runner = runner or get_runner()
    factory = factory or session_factory()
    seen = {"run": 0, "running": 0, "limited": 0, "busy": 0, "error": 0}
    last = ""
    with factory() as db:
        ids = waiting_ids(db, limit)
    for cid in ids:
        if seen["run"] >= SWEEP_RUNS:
            break
        try:
            with factory() as db:
                site = db.scalar(select(Site).where(Site.client_id == cid))
                if not waiting(db, cid, site):  # пока шел проход, клиент запустил сам
                    continue
                if not try_acquire():
                    seen["busy"] += 1
                    break
                c = start(db, cid, site, tools, runner, auto=True)
                seen[c.kind if c.kind in seen else "error"] += 1
        except Exception:  # noqa: BLE001 - один клиент не останавливает проход; в журнал только тип ошибки
            seen["error"] += 1
            last = type(sys.exc_info()[1]).__name__
            log.warning("досылка диагностики: клиент пропущен (%s)", last)
    if last and not any(seen[k] for k in ("run", "running", "limited", "busy")):
        raise job_health.AllFailed(last)
    return seen


def _sweep_loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        try:
            seen = job_health.sweep("site_plan", sweep_once)
            if any(seen.values()):
                log.info("досылка диагностики: %s", " ".join("%s=%d" % kv for kv in sorted(seen.items())))
        except Exception:  # noqa: BLE001 - база недоступна и т. п.: следующий проход
            log.warning("досылка диагностики: проход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


def sweep_on() -> bool:
    return os.getenv("ECHO_SITE_PLAN_SWEEP", "on").strip().lower() != "off"


def sweep_enabled(settings) -> bool:
    """Досылка включена вместе с автозапуском (ECHO_SITE_AUTO_PLAN), отдельно выключается ECHO_SITE_PLAN_SWEEP=off."""
    return bool(settings.site_auto_plan) and sweep_on()


def start_sweeper(settings, interval: int = SWEEP_INTERVAL, first: int = SWEEP_FIRST) -> bool:
    """Поток досылки в процессе API (служба одна, uvicorn без workers). Повторный вызов поток не множит."""
    global _sweeper
    on = sweep_enabled(settings)
    job_health.watch("site_plan", on)
    if not on:
        return False
    with _sweeper_lock:
        if _sweeper is not None and _sweeper.is_alive():
            return False
        _sweeper = threading.Thread(target=_sweep_loop, args=(interval, first), name="site-plan-sweep", daemon=True)
        _sweeper.start()
    return True


def view(db: Session, client_id, auto: bool = True) -> dict:
    """Ответ GET /api/site/plan. outdated: адрес сайта сменился после запуска. running: запуск идет и не оборван.
    waiting: диагностика этого адреса еще не запускалась и ее поставит автозапуск (Issue #439); auto=False (выключатель
    ECHO_SITE_AUTO_PLAN=off) его не обещает, остается только кнопка. retry_at: когда сервер сам повторит проверку,
    закончившуюся «нет данных» (null: не повторит)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == client_id))
    if auto and site is not None and work_access.enforcing():
        auto = work_access.allows(db, client_id, "diagnostics")
    out = {"site": site.url if site else None, "running": False, "started_at": None, "finished_at": None, "plan": None,
           "outdated": False, "retry_after": 0, "waiting": auto and site is not None, "retry_at": None}
    if row is None:
        return out
    out["waiting"] = auto and site is not None and row.site_url != site.url  # диагностика этого адреса еще не запускалась (Issue #439)
    fresh = db.scalar(select(_fresh(SitePlan.started_at, STALE_SECONDS)).where(SitePlan.client_id == client_id))
    out["running"] = bool(row.running and fresh)
    own = own_result(row.result, row.site_url)
    if auto and site is not None and row.running and not fresh and retry_left(own):
        out["waiting"] = True  # запуск оборван без результата: снова ждет, автозапуск и досылка его подберут (решение 958)
    if auto and not out["running"]:
        out["retry_at"] = site_health._iso(promised_retry(db, client_id, row, site))
    out["started_at"] = site_health._iso(row.started_at)
    out["finished_at"] = site_health._iso(row.finished_at)
    # пункты, которые закрывает правка (Issue #365); внутренний срез для сравнения прогонов клиенту не отдается (Issue #970)
    out["plan"] = site_plan_changes.public(site_edit.overlay_plan(db, client_id, site, row.result))
    # итог прежнего адреса устарел и тогда, когда строка уже относится к новому адресу, а его запуск оборвался (#983)
    out["outdated"] = bool(row.result is not None and site is not None and (row.site_url != site.url or own is None))
    if row.finished_at is not None and site is not None and row.site_url == site.url and not out["running"]:
        left = db.scalar(select(func.extract("epoch", SitePlan.finished_at + text("interval '%d seconds'" % PLAN_INTERVAL)
                                             - func.now())).where(SitePlan.client_id == client_id))
        out["retry_after"] = max(0, int(left or 0) + (1 if left and left > 0 else 0))
    return out
