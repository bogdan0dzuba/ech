"""Наборы тем из ech-content при доставке (задача З5 docs/CLIENT-PIPELINE.md, docs/CONTENT-REPO.md, раздел 4, пункт 7).

Тред набора тем (решение 130) кладет JSON формата docs/STRATEGY.md, раздел 4, в `content/<slug>/topics/<ГГГГ-ММ-ДД>.json`.
Доставка уже забирает статьи этого репозитория и вызывает `echo_api.publishing import-release --topic-sets`: здесь для каждого
клиента из базы берется набор с самой поздней датой в имени и загружается той же проверкой, что ручная вставка в админке
(`strategy_service.import_delivered_topic_set`). Журнал платформы пишет `strategy.topics_delivery` (id, число тем, хеши).

Статусы отчета: `topics_loaded` (набор загружен), `topics_unchanged` (такой набор у сайта уже был), `topics_skipped`
(остановка клиента, #627, сайта у клиента еще нет, набор сделан по прежней версии брифа или исчерпан предел наборов в сутки (его считают и ручные
загрузки админа): код команды не меняется и код 3 по статьям не прячется; набор подхватит следующий коммит ech-content или
ручной запуск с `reimport`), `topics_refused` (набор не принят из-за формата, `source`, ПДн или даты: код 3 команды, каждый следующий
запуск с этим файлом красный, пока не появится набор с более поздней датой),
`topics_error` (сбой базы: следующий запуск повторит, код 1). В отчете коды причин без текста запросов и без адресов.
После нового набора в той же транзакции пробуется первый черновик стратегии (`svc.build` с `delivery`), а если план у
клиента уже был, черновик следующего (`strategy_next.run`). Его отсутствие
статус `topics_loaded` не меняет: не готовы данные, исчерпан предел сборок или сбой самого расчета (тип ошибки в журнале
сервера), клиент собирает план кнопкой. Набор откатывается вместе с черновиком только при ошибке базы.
Только последний файл по дате: старые наборы в каталоге ничего не значат, а удаление файла набор в базе не снимает.
"""
import json
import logging
import os
import re
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from echo_api import service_hold, strategy_next
from echo_api import strategy as st
from echo_api import strategy_service as svc
from echo_api.models import Client

from .importer import HOLD_REASON, FileReport, _lock_client_slug

log = logging.getLogger("echo_api.publishing.topic_sets")

TOPICS_DIR = "topics"
DRAFT_WAITS = ("draft_not_ready", "rate_limited", "work_unavailable")  # черновика нет по правилам, это не сбой
NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")
MAX_FILE = st.MAX_BYTES * 2  # как маршрут ручной загрузки: тело больше 512 КБ не разбирается


def _latest(topics_dir: Path) -> tuple[str, date] | None:
    best = None
    for name in os.listdir(topics_dir):
        m = NAME_RE.fullmatch(name)
        if not m:
            continue
        try:
            day = date.fromisoformat(m.group(1))
        except ValueError:
            continue  # 2026-02-30: такого дня нет, файл не считается набором
        if best is None or day > best[1]:
            best = (name, day)
    return best


def _draft(db, client_id, ts) -> None:
    """Первый план по новому набору; если план у клиента уже был, следующий. Согласует его система, если клиент не
    согласует планы сам (strategy_next)."""
    try:
        with db.begin_nested():
            svc.build(db, client_id, None, delivery=ts)
    except svc.StrategyError as exc:
        if exc.code not in DRAFT_WAITS:
            raise
        if exc.code != "draft_not_ready":
            return
    strategy_next.run(db, client_id)


def import_client_topics(sessions, client_slug: str, client_root: Path, *, merge_sha: str, dry_run: bool = False,
                         today: date | None = None) -> list[FileReport]:
    """Загрузить набор тем клиента `client_slug` из `client_root/topics`. Пустой список: каталога или файлов набора нет."""
    topics_dir = client_root / TOPICS_DIR
    if not topics_dir.exists() and not topics_dir.is_symlink():
        return []
    rel_dir = TOPICS_DIR
    if topics_dir.is_symlink() or not topics_dir.is_dir():
        return [FileReport(rel_dir, "topics_refused", "not_a_directory")]
    latest = _latest(topics_dir)
    if latest is None:
        return []
    name, day = latest
    rel = "%s/%s" % (TOPICS_DIR, name)
    today = today or datetime.now(UTC).date()
    if day > today + timedelta(days=1):  # будущая дата в имени закрыла бы собой все настоящие наборы
        return [FileReport(rel, "topics_refused", "future_date")]
    path = topics_dir / name
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        return [FileReport(rel, "topics_refused", "not_a_file")]
    if info.st_size > MAX_FILE:
        return [FileReport(rel, "topics_refused", "too_large")]
    try:
        body = json.loads(path.read_bytes().decode("utf-8"))
    except (ValueError, RecursionError, OSError):  # UnicodeDecodeError это ValueError
        return [FileReport(rel, "topics_refused", "bad_json")]
    try:
        with sessions() as db:
            client_id = db.scalar(select(Client.id).where(Client.slug == client_slug))
            if client_id is None:
                return [FileReport(rel, "topics_skipped", "client_missing")]
            _lock_client_slug(db, client_id, client_slug)
            if service_hold.service_hold(db, client_id) is not None:
                db.rollback()
                return [FileReport(rel, "topics_skipped", HOLD_REASON)]
            try:
                ts, new = svc.import_delivered_topic_set(db, client_id, body, merge_sha=merge_sha)
            except svc.StrategyError as exc:
                db.rollback()
                if exc.code in ("no_site", "brief_mismatch", "rate_limited", "work_unavailable"):  # не загружен и не нужен человеку по каждому коммиту: ждем нового набора
                    return [FileReport(rel, "topics_skipped", exc.code)]
                where = "".join(":%s" % x for x in (exc.extra.get("index"), exc.extra.get("field")) if x is not None)
                return [FileReport(rel, "topics_refused", exc.code + where)]
            if new and not dry_run:
                # Сохраняем набор и первый черновик вместе. Повтор старого файла не запускает сборку.
                try:
                    _draft(db, client_id, ts)
                except SQLAlchemyError:
                    raise
                except Exception as exc:  # noqa: BLE001 - сбой расчета не отменяет прием набора: только тип, без данных клиента
                    log.warning("черновик стратегии не собран (%s)", type(exc).__name__)
            if dry_run:
                db.rollback()
            else:
                db.commit()
            return [FileReport(rel, "topics_loaded" if new else "topics_unchanged", "%d тем" % len(ts.topics) if new else "")]
    except Exception as e:  # noqa: BLE001 - текст ошибки может нести данные: только тип
        return [FileReport(rel, "topics_error", type(e).__name__)]
