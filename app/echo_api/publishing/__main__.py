"""Запуск публикатора: `python -m echo_api.publishing status|run|import` (таймер echo-publisher, ARCHITECTURE.md).

`import-release <content> --merge-sha SHA [--dry-run] [--topic-sets]`: все клиенты каталога; `--topic-sets` (только ech-content,
echo-ctl content-import-ext) после статей клиента загружает его набор тем из `topics/` (topic_sets.py, З5)
и новые заголовки вышедших страниц из `improve/` (improve_answers.py).

`import <клиент> <путь> [--merge-sha SHA] [--pr N] [--main-ref REF] [--dry-run [--no-git-check]]`: читает content/<клиент>/<ГГГГ-ММ>/NN-slug.md и
импортирует статьи в базу (Issue #226, importer.py). Коды выхода: 0 всё в порядке, 1 ошибка файла или базы,
2 неверные аргументы, 3 импорт отказал (статья уже в публикации, а файл изменен, или набор тем не принят): нужен человек.

Боевые адаптеры отдает LiveSource (live.py): канал `site`, у клиента одна площадка: WordPress (доступ клиента из кабинета,
решение 76), иначе блог на поддомене (решение 120; при обоих побеждает WordPress), иначе `no_adapter`.
Репозиторий сайта, Тильда (подключение админом, решение 813) и Telegram (канал `tg`, #109) отдает тот же LiveSource по своим
условиям; без них `no_adapter`.
Таймер echo-publisher включает координатор (решения 74 и 98); пока он выключен, живых публикаций нет.
Без ECHO_MARKER_SECRET публикатор не стартует.

Оповещения нам о `unknown` и `failed` (Issue #322, A-INT-01, решение 95) уходят в Telegram через `telegram_notifier`
(alerts.send: токен бота из кабинета, чат привязан в админке, иначе TELEGRAM_ALERT_CHAT_ID). Доставкой считается только подтвержденный ответ Telegram:
вывод в stderr, False и исключение не снимают флаг строки. `status` печатает `alerts_pending N oldest_age_s S max_tries K`:
ждущие оповещения, возраст самого старого (в секундах) и наибольшее число неудачных отправок.

`restore-hold --since ВРЕМЯ`: вручную включить запрет отправки после восстановления базы (Issue #373, решение 86) и
пометить очередь на сверку окна с ВРЕМЯ (ISO 8601 с поясом, время копии). Обычно запрет включается сам (опознание
базы); вручную нужно, если базу восстановили так, что ее oid не поменялся. Снимает запрет только человек в админке.
`status` печатает и состояние запрета.

`import-release` с переменной окружения ECHO_IMPORT_SOURCE=release|ext (ее ставит echo-ctl; у ext еще
ECHO_IMPORT_COMMIT_TIME, время коммита ech-content) после полного прохода (код 0 или 3) пишет отметку импорта в базу
(`content_import_mark`, Issue #622, решение 1259): по ней снятие запрета проверяет повторный импорт, а доставка
ech-content решает, импортировать ли вершину. Без переменной отметки нет (ручной запуск, проба).
`import-mark ext`: строка отметки для echo-ctl content-ext-prepare: `content-ext=<sha> ct=<время> missing=<N> rc=<0|3>`
или `content-ext=нет`.

Очередь «Ждет решения» (Issue #621, решение 150, attention.py) без админки: `attention` печатает счетчики и
строки очереди (только id, канал, статус, признаки и код причины, без адресов, названий и текстов: вывод идет в
журнал Actions публичного репозитория); `decide КЛИЕНТ ПУБЛИКАЦИЯ published|not_published|failed [--confirm]` (адрес
для published одной строкой из stdin, чтобы его не было в аргументах и журнале) и `retry КЛИЕНТ ПУБЛИКАЦИЯ
[--confirm]`. Коды: 0 решено, 2 неверные аргументы, 3 решение отклонено (код в stderr). В журнал клиента решение
пишется с ролью admin без человека (команду запускает координатор через Actions).
"""
import argparse
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select

from echo_api.database import session_factory
from echo_api.models import IndexnowSubmission, Publication

from . import attention, live_page, old_prices, restore_guard
from .live import LiveSource
from .marker import MarkerSecretMissing, marker_secret_from_env
from .publisher import Publisher, telegram_notifier, utcnow

INDEXNOW_UNTIL = 540.0  # секунд от старта: дальше IndexNow блоги не начинает, предел службы 600 (echo-publisher.service)


def status() -> int:
    with session_factory()() as db:
        rows = db.execute(select(Publication.status, func.count()).group_by(Publication.status)).all()
        stale = db.scalar(select(func.count()).select_from(Publication).where(
            Publication.status == "unknown", Publication.attempt_started_at < utcnow() - timedelta(hours=24)))
        st = restore_guard.state(db)
        cnt = restore_guard.counts(db)
        need = restore_guard.missing_imports(db, st.hold_since, utcnow()) if st.held else []
        n, since, tries = db.execute(select(func.count(), func.min(func.coalesce(Publication.alert_since, Publication.updated_at)),
                                            func.coalesce(func.max(Publication.alert_tries), 0))
                                     .where(Publication.alert_pending.is_(True))).one()
        alerts = (n, "нет данных" if since is None else max(0, int((utcnow() - since).total_seconds())), tries)
    for name, n in sorted(rows):
        print("%s %d" % (name, n))
    print("unknown_over_24h %d" % stale)
    print("restore_hold %s%s" % ("yes" if st.held else "no",
                                 " reason=%s window_from=%s" % (st.hold_reason, st.window_from.isoformat()
                                                                if st.window_from else "нет данных") if st.held else ""))
    if st.held:  # до снятия нужен полный импорт после включения запрета (Issue #622)
        print("restore_missing_imports %s" % (",".join(need) or "none"))  # ASCII: белый список знаков publisher-status
    print("restore_check %d" % sum(cnt["restore_check"].values()))
    print("alerts_pending %d oldest_age_s %s max_tries %d" % alerts)
    with session_factory()() as db:
        for name, n in sorted(db.execute(select(IndexnowSubmission.status, func.count()).group_by(IndexnowSubmission.status)).all()):
            print("indexnow_%s %d" % (name, n))
        # резерв без итога старше часа: процесс оборвался между резервом и записью итога; автоповтора нет, смотрит человек
        stuck = db.scalar(select(func.count()).select_from(IndexnowSubmission).where(
            IndexnowSubmission.status == "reserved", IndexnowSubmission.reserved_at < utcnow() - timedelta(hours=1)))
        print("indexnow_reserved_over_1h %d" % stuck)
        for name, n in attention.counts(db).items():
            print("attention_%s %d" % (name, n))
        print("attention_old_prices %d" % len(old_prices.outdated(db)))
    return 0


def _reason_code(reason: str) -> str:
    """Код причины без подробностей адаптера (там бывают адреса): до первого двоеточия или пробела."""
    code = (reason or "").split(":", 1)[0].split(" ", 1)[0]
    return code[:60] or "-"


def attention_cmd() -> int:
    now = utcnow()
    with session_factory()() as db:
        cnt = attention.counts(db)
        pubs = attention.publications(db)
        arts = attention.articles(db)
    for name, n in cnt.items():
        print("attention_%s %d" % (name, n))
    for p in pubs:
        age = "-"  # вывод только ASCII: echo-ctl пропускает в публичный журнал только белый список знаков
        if p["updated_at"]:
            age = "%d" % max(0, (now - datetime.fromisoformat(p["updated_at"])).total_seconds() // 3600)
        print("publication %s client %s channel %s status %s needs_human %s maybe_posted %s reason %s age_h %s actions %s"
              % (p["id"], p["client_id"], p["channel"], p["status"], "yes" if p["needs_human"] else "no",
                 "yes" if p["maybe_posted"] else "no", _reason_code(p["reason"]), age, ",".join(p["actions"])))
    for a in arts:
        print("article %s client %s status %s comment %s" % (a["id"], a["client_id"], a["status"],
                                                            "yes" if a["comment"].strip() else "no"))
    return 0


def decide_cmd(argv, kind: str) -> int:
    import uuid

    ap = argparse.ArgumentParser(prog="python -m echo_api.publishing " + kind)
    ap.add_argument("client", type=uuid.UUID)
    ap.add_argument("publication", type=uuid.UUID)
    if kind == "decide":
        ap.add_argument("outcome", choices=("published", "not_published", "failed"))
    ap.add_argument("--confirm", action="store_true", help="площадка проверена человеком: повтор не создаст дубль")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    url = ""
    if kind == "decide" and args.outcome == "published":
        url = sys.stdin.readline().strip()
    try:
        with session_factory()() as db, db.begin():
            if kind == "decide":
                status = attention.decide(db, args.client, args.publication, args.outcome, user_id=None, role="admin",
                                          now=utcnow(), url=url, confirmed=args.confirm)
            else:
                status = attention.retry(db, args.client, args.publication, user_id=None, role="admin", now=utcnow(),
                                         confirmed=args.confirm)
    except attention.DecisionError as e:
        print("%s: %s" % (kind, e.code), file=sys.stderr)
        return 3
    print("%s %s status %s" % (kind, args.publication, status))
    return 0


def restore_hold_cmd(argv) -> int:
    ap = argparse.ArgumentParser(prog="python -m echo_api.publishing restore-hold")
    ap.add_argument("--since", required=True, help="начало окна: время копии базы, ISO 8601 с часовым поясом")
    try:
        args = ap.parse_args(argv)
        since = datetime.fromisoformat(args.since)
    except SystemExit as e:
        return int(e.code or 0)
    except ValueError:
        print("restore-hold: --since не ISO 8601", file=sys.stderr)
        return 2
    try:
        with session_factory()() as db, db.begin():
            marked = restore_guard.hold(db, utcnow(), window_from=since)
    except restore_guard.GuardError as e:
        print("restore-hold: %s" % e, file=sys.stderr)
        return 2
    print("restore_hold yes marked %d" % marked)
    return 0


def _deletion_alerts() -> None:
    """Оповещения оператору по заявкам на удаление данных (Issue #627): проход публикатора раз в 5 минут единственный
    частый таймер, отдельного нет. Независимо от публикации: сбой не меняет ни результат, ни код выхода."""
    from echo_api import deletion_alerts

    try:
        for name, n in sorted(deletion_alerts.run(session_factory()).items()):
            print("deletion_alerts_%s %d" % (name, n))
    except Exception as e:  # noqa: BLE001 - база или Telegram недоступны: в журнал только тип
        print("deletion_alerts_error %s" % type(e).__name__, file=sys.stderr)


def run(monotonic=time.monotonic) -> int:
    started = monotonic()  # срок запуска общий с заявками на удаление и IndexNow: службу systemd обрывает через 10 минут
    _deletion_alerts()
    try:
        secret = marker_secret_from_env()
    except MarkerSecretMissing as e:
        print(str(e), file=sys.stderr)
        return 2
    report = Publisher(session_factory(), LiveSource(secret, tilda_notify=telegram_notifier), telegram_notifier,
                       secret=secret, page_ok=lambda url: live_page.check(url) == live_page.OK,
                       started=started, monotonic=monotonic).run_once()
    for name, n in sorted(report.counts.items()):
        print("%s %d" % (name, n))
    # IndexNow (Issue #39, решение 128): независимая операция после прохода, по умолчанию выключена (ECHO_INDEXNOW=1);
    # любой сбой здесь не меняет результат публикации и не меняет код выхода
    from echo_api import indexnow_service

    budget = min(indexnow_service.RUN_BUDGET, max(0.0, INDEXNOW_UNTIL - (monotonic() - started)))
    for name, n in sorted(indexnow_service.run_once(session_factory(), budget=budget, monotonic=monotonic).items()):
        print("indexnow_%s %d" % (name, n))
    return 0


def import_cmd(argv) -> int:
    from collections import Counter

    from .content import ContentError
    from .importer import ImportFileError, check_provenance, head_sha, import_tree

    ap = argparse.ArgumentParser(prog="python -m echo_api.publishing import", add_help=True)
    ap.add_argument("client", help="slug клиента в базе (совпадает с каталогом content/<клиент>)")
    ap.add_argument("path", type=Path, help="файл статьи, каталог месяца или каталог клиента")
    ap.add_argument("--merge-sha", default=os.environ.get("ECHO_MERGE_SHA", ""),
                    help="коммит main, из которого берутся файлы (по умолчанию HEAD репозитория пути)")
    ap.add_argument("--pr", type=int, default=None, help="номер PR статьи (только если путь это один файл статьи)")
    ap.add_argument("--main-ref", default="origin/main", help="ветка main для проверки происхождения коммита")
    ap.add_argument("--no-git-check", action="store_true",
                    help="не проверять рабочую копию; только вместе с --dry-run (в базу пишется лишь проверенное происхождение)")
    ap.add_argument("--dry-run", action="store_true", help="разобрать и проверить, в базе ничего не менять")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:  # --help: 0, неверные аргументы: 2
        return int(e.code or 0)
    if args.no_git_check and not args.dry_run:
        print("import: --no-git-check допустим только с --dry-run", file=sys.stderr)
        return 2
    try:
        sha = args.merge_sha or head_sha(args.path)
        if not args.no_git_check:
            check_provenance(args.path, sha, args.main_ref)
        reports = import_tree(session_factory(), args.client, args.path, merge_sha=sha, pr_number=args.pr,
                              dry_run=args.dry_run)
    except (ContentError, ImportFileError) as e:
        print("import: %s" % e, file=sys.stderr)
        return 1
    for r in reports:
        print("%s\t%s\t%s\t%s" % (r.status, r.path, r.slug, r.reason))
    counts = Counter(r.status for r in reports)
    print("итого: " + _totals(counts, reports) + (" (проба, база не менялась)" if args.dry_run else ""))
    if counts["error"]:
        return 1
    return 3 if counts["refused"] or counts["capped"] else 0


def _totals(counts, reports) -> str:
    """Счетчики итогов и отдельно причины отказа: `file_removed N` (файла статьи в снимке нет, Issue #619) и
    `brief_stale N` (статья написана по другой версии брифа или с прежними ценами, `price_changed`).
    Формат «слово число» через запятую читает echo-ctl (content-import-ext), другие слова сюда не добавлять."""
    from .importer import NO_FILE, REMOVED

    removed = sum(1 for r in reports if r.path == NO_FILE and r.status in ("withdrawn", "refused"))
    stale = sum(1 for r in reports if r.status == "refused" and r.reason in ("brief_stale", "price_changed"))
    items = sorted(counts.items()) + [(k, n) for k, n in ((REMOVED, removed), ("brief_stale", stale)) if n]
    return ", ".join("%s %d" % kv for kv in items) or "нет файлов"


def _print_reports(reports_by_client: dict, dry_run: bool) -> int:
    from collections import Counter

    counts = Counter()
    every = []
    for client, reports in reports_by_client.items():
        for r in reports:
            counts[r.status] += 1
            every.append(r)
            print("%s\t%s\t%s\t%s\t%s" % (r.status, client, r.path, r.slug, r.reason))
    print("итого: " + _totals(counts, every) + (" (проба, база не менялась)" if dry_run else ""))
    if counts["error"] or counts["topics_error"] or counts["improve_error"]:
        return 1
    return 3 if counts["refused"] or counts["capped"] or counts["topics_refused"] else 0


def _mark_source(source: str | None) -> tuple[str, int | None]:
    """Источник отметки импорта: только из окружения echo-ctl и только если он совпал с источником снимка `source`;
    ('', None): импорт идет как обычно, отметки не будет (ручной запуск; прежний echo-ctl не передает время коммита
    ech-content, без него доставка не сравнит вершину). ValueError при неверном времени коммита."""
    if source not in restore_guard.IMPORT_SOURCES or source != os.environ.get("ECHO_IMPORT_SOURCE", ""):
        return "", None
    raw = os.environ.get("ECHO_IMPORT_COMMIT_TIME", "")
    if source == "release":
        if raw:
            raise ValueError("ECHO_IMPORT_COMMIT_TIME только у ext")
        return source, None
    if not raw:
        print("import-release: нет ECHO_IMPORT_COMMIT_TIME, отметка импорта в базу не пишется", file=sys.stderr)
        return "", None
    if not re.fullmatch(r"[1-9][0-9]{8,10}", raw):
        raise ValueError("ECHO_IMPORT_COMMIT_TIME: время коммита ech-content в секундах")
    return source, int(raw)


def import_release_cmd(argv) -> int:
    """`import-release <каталог content релиза> --merge-sha SHA [--dry-run]`: все клиенты каталога (сервер, echo-ctl)."""
    from .content import ContentError
    from .importer import ImportFileError, import_release, unaccepted_articles

    ap = argparse.ArgumentParser(prog="python -m echo_api.publishing import-release")
    ap.add_argument("content", type=Path, help="каталог content/ релиза")
    ap.add_argument("--merge-sha", required=True, help="коммит main, из которого собран релиз (40 hex)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--topic-sets", action="store_true",
                    help="после статей загрузить наборы тем клиентов из content/<клиент>/topics/ (только ech-content)")
    # источник снимка (Issue #619): echo-ctl передает его переменной окружения, а не ключом, чтобы новый echo-ctl
    # (применяется при слиянии) не ломал импорт прежним релизом, который ключа не знает; пусто: клиенты без каталога
    # не сверяются (прежнее поведение)
    ap.add_argument("--source", choices=("release", "ext"), default=os.environ.get("ECHO_IMPORT_SOURCE") or None,
                    help="откуда снимок: release (релиз кода) или ext (ech-content); по умолчанию ECHO_IMPORT_SOURCE")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    try:
        source, commit_time = _mark_source(args.source)
    except ValueError as e:
        print("import-release: %s" % e, file=sys.stderr)
        return 2
    if source and not re.fullmatch(r"[0-9a-f]{40}", args.merge_sha):
        print("import-release: для отметки импорта --merge-sha 40 hex", file=sys.stderr)
        return 2
    started = utcnow()  # до чтения файлов: для снятия запрета считается импорт, начатый после его включения
    try:
        reports = import_release(session_factory(), args.content, merge_sha=args.merge_sha, dry_run=args.dry_run,
                                 topic_sets=args.topic_sets, source=args.source, now=started)
    except (ContentError, ImportFileError) as e:
        print("import-release: %s" % e, file=sys.stderr)
        return 1
    rc = _print_reports(reports, args.dry_run)
    if source and not args.dry_run and rc in (0, 3):
        missing = sum(1 for rs in reports.values() for r in rs if r.status == "skipped" and r.reason == "client_missing")
        try:
            with session_factory()() as db, db.begin():
                restore_guard.record_unaccepted(db, unaccepted_articles(args.content, reports), utcnow())
                restore_guard.record_import(db, source, sha=args.merge_sha, commit_time=commit_time, missing=missing,
                                            rc=rc, started_at=started, finished_at=utcnow())
        except Exception as e:  # noqa: BLE001 - без отметки импорт для запрета и доставки не засчитан: код 1, повтор
            print("import-release: отметку импорта записать не удалось: %s" % type(e).__name__, file=sys.stderr)
            return 1
    return rc


def import_mark_cmd(argv) -> int:
    """`import-mark ext`: отметка последнего импорта ech-content из базы одной строкой (для echo-ctl)."""
    if argv != ["ext"]:
        print("python -m echo_api.publishing import-mark ext", file=sys.stderr)
        return 2
    with session_factory()() as db:
        m = restore_guard.imports(db)["ext"]
    if m is None or m.commit_time is None:
        print("content-ext=нет")
    else:
        print("content-ext=%s ct=%d missing=%d rc=%d" % (m.sha, m.commit_time, m.missing, m.rc))
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["status"]:
        return status()
    if argv == ["run"]:
        return run()
    if argv and argv[0] == "import":
        return import_cmd(argv[1:])
    if argv and argv[0] == "restore-hold":
        return restore_hold_cmd(argv[1:])
    if argv and argv[0] == "import-release":
        return import_release_cmd(argv[1:])
    if argv and argv[0] == "import-mark":
        return import_mark_cmd(argv[1:])
    if argv == ["attention"]:
        return attention_cmd()
    if argv and argv[0] in ("decide", "retry"):
        return decide_cmd(argv[1:], argv[0])
    print("python -m echo_api.publishing status|run|import|import-release|import-mark|restore-hold|attention|decide|retry",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
