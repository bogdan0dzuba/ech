"""Канал входа в ech-content: сервер сам готовит файлы для тредов (PR 829, З6 docs/CLIENT-PIPELINE.md, решение 829).

Раньше владелец скачивал архив «Выгрузить вход для набора тем» (topics_input) и «Выгрузить для генерации»
(generation_input) и переносил его в ech-content руками. Теперь работа `content-input.yml` (окружение production, ключ
записи ech-content) берет у сервера через `echo-ctl content-input` ТОЛЬКО то, чего в ech-content еще нет, и коммитит в
`content/<slug>/`:
  brief-public.md  облачный бриф последней одобренной владельцем версии, побайтно (текст как у выгрузки из админки);
                   запись в журнал выгрузки брифа (получатель ech-content, решение 87) сервер делает ДО выдачи файла
  site-pages.tsv   свои страницы сайта (список и формат как у topics_input и generation_input); первой строкой
                   HOLD_MARK, пока новые статьи стоят по индексу Google (page_watch_gate): новое не пишется;
                   следом LONG_MARK, если назван канал в Дзене, ленту сайта он еще не принял и включены анонсы в
                   Telegram: пост туда развернутый
                   следом FORMATS_MARK, какие форматы постов для соцсетей брать чаще и реже (post_results), без чисел
                   затем article_traits.MARK, какие статьи у клиента работают лучше и хуже (article_review.works),
                   и FOUND_MARK, страницы, которые люди уже находят в поиске (article_review.found_pages): адреса из
                   этого же списка; без чисел, меняются раз в месяц
                   последней MONTH_CAP_MARK, сколько статей месяца примет импорт (потолок тарифа), если он задан
  topic-phrases.txt  общие фразы об услугах (phrases_export, #1773): без чисел, дат, ссылок и названий, два слоя защиты
  queries-yandex.tsv  запросы с числами больше не передаются (решение 1853): лежащий файл заменяется пустым
  improve-tasks.json  вышедшие страницы, которым нужен новый заголовок (page_improve.tasks, docs/PAGE-IMPROVE.md):
                   только с разрешения владельца на правку страниц, без чисел поиска; ответы идут обратно доставкой.
                   У клиента, которого не обслуживаем (остановка, заявка на удаление, нет права на работу), здесь же
                   «service_off»: очередь статей и замер Вордстата его пропускают (#1856). Снова обслуживаем: снимается
  plan.tsv         темы согласованного плана (generation_input.prepare), с отметкой `# plan_sha=<хеш плана>`

Что решает человек и что не меняется:
- облачный бриф уходит только после одобрения владельцем (одобрение это согласие, решения 20 и 87): без него отказ;
- вход (бриф и страницы) выдается вместе, когда у клиента есть хотя бы одна своя страница: пустой список дал бы каждой
  теме «нужна проверка»; до этого бриф за пределы России не уходит;
- план месяца согласует система, а если владелец проекта взял это на себя, то он (решение 1267);
- plan.tsv использует сохраненную категорию `ymyl` или «нет» по умолчанию. Значение по умолчанию не записывается как
  ручное решение. Если часть новых тем требует исправления набора, идут только подходящие, счетчик
  `plan_topics_dropped`;
- файл plan.tsv без отметки `# plan_sha=` считается ручным (его положил человек) и не перезаписывается; файл с отметкой
  заменяется только новым согласованным планом (другой хеш); правки человека в файле того же плана сохраняются;
- публичный клиент Echo AI, клиент с остановленным обслуживанием, заявкой на удаление, случайным slug без читаемого
  имени из адреса сайта (решение 825), без сайта или без одобренного брифа не выдается (правила
  topics_input.preview: один источник причин);
- в папку, которая лежит в ech-content и не принадлежит клиенту, ничего не выдается (`_foreign`, #1893): имя, которое
  назначил сервер, меняется на следующее свободное, иначе клиент пропускается (счетчик `folder_taken`);
- чисел Search Console и GA4 и контактов брифа в файлах нет (решения 100 и 110): источники те же, что у выгрузок из
  админки.

Вход: манифест того, что УЖЕ лежит в ech-content (строки `slug<TAB>файл<TAB>признак`: sha256 файла; у plan.tsv значение
отметки `# plan_sha=` или `manual`). Выдается только отличающееся: повтор без изменений не выдает файлы.
Первое подтверждение плана пишется один раз в журнал платформы.
Выход одной строкой JSON: {"schema": 1, "items": [{"slug", "files": {имя: текст}}], "counts": {...}}.
Перед выдачей у каждого клиента сервер согласует готовый план месяца или собирает и согласует следующий
(`strategy_next`, счетчики `next_draft` и `plan_approved`; `no_draft_*`: новый план нужен, но не собран, и почему).
Если планы согласует клиент, новый план ждет его.
В счетчиках только фиксированные имена и числа, без имен клиентов: их печатает workflow в публичный журнал.
"""
import hashlib
import json
import logging
import re
import sys
import traceback
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import (
    access,
    article_review,
    client_slug,
    dzen_setup,
    page_improve,
    page_trials,
    page_watch_gate,
    phrases_export,
    post_results,
    queries_export,
    service_hold,
    service_package,
    strategy_next,
    work_access,
)
from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import strategy_service as svc
from echo_api import topics_input as tin
from echo_api.models import BriefExport, Client, PlatformAuditLog, now
from echo_api.publishing import crosspost

log = logging.getLogger("echo_api.content_input")

SCHEMA = 1
RECIPIENT = gen.RECIPIENT  # ech-content
EXPORT = "content_input.export"  # журнал платформы: канал выдал файлы клиента
FOLDER_TAKEN = "content_input.folder_taken"  # журнал платформы: папка с именем клиента чужая, выдачи нет
IMPROVE = "improve-tasks.json"
FILES = ("brief-public.md", "site-pages.tsv", "plan.tsv", queries_export.NAME, IMPROVE, phrases_export.NAME)
# запросы Вебмастера: только общие фразы после маски; прежний файл с числами лишь забирается
SEARCHES = ((queries_export, "queries_error"), (phrases_export, "phrases_error"))
BRIEF_WAIT = ("no_brief", "incomplete", "pii_found", "not_approved_brief")  # коды topics_input._brief_block
MANUAL = "manual"
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")  # как CLIENT_RE в scripts/check_content_range.py
HEX64 = re.compile(r"[0-9a-f]{64}")
MARK_PREFIX = "# plan_sha="
MAX_LINES = 5000
MAX_FILE_BYTES = 1000000  # раннер пропускает клиента с файлом больше 1 МиБ (scripts/content_input_apply.py)
MAX_TOTAL_BYTES = 5000000  # текст файлов за один ответ: JSON с экранированием должен уместиться в 8 МиБ (echo-ctl)
COUNT_KEY = re.compile(r"[a-z_]{1,40}")


class ManifestError(ValueError):
    pass


def parse_manifest(text: str) -> dict:
    """{slug: {имя файла: признак}}. Строгий разбор: любая неверная строка отвергает весь манифест (не «пропустить
    плохое»): иначе файл показался бы отсутствующим и был бы перезаписан."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > MAX_LINES:
        raise ManifestError("слишком много строк")
    out: dict = {}
    for n, line in enumerate(lines, 1):
        parts = line.split("\t")
        if len(parts) != 3:
            raise ManifestError("строка %d: нужно три поля через табуляцию" % n)
        slug, name, token = parts
        if not SLUG_RE.fullmatch(slug):
            raise ManifestError("строка %d: slug" % n)
        if name not in FILES:
            raise ManifestError("строка %d: имя файла" % n)
        if not (HEX64.fullmatch(token) or (name == "plan.tsv" and token == MANUAL)):
            raise ManifestError("строка %d: признак файла" % n)
        if name in out.setdefault(slug, {}):
            raise ManifestError("строка %d: повтор" % n)
        out[slug][name] = token
    return out


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan_text(prep: dict, ymyl: dict) -> str:
    """plan.tsv с отметкой плана второй строкой: комментарии `#` читают и генерация, и проверка статей."""
    body = gen.plan_tsv(prep["rows"], ymyl)
    head, _, rest = body.partition("\n")
    return "%s\n%s%s\n%s" % (head, MARK_PREFIX, prep["plan"]["plan_sha"], rest)


def _plan_file(db: Session, client: Client, brief_sha: str, have: str | None, counts: Counter,
               brief_changes: bool = False) -> tuple[str | None, str | None]:
    """Пара (текст для выдачи, подтвержденная отметка плана). `brief_changes`: в ech-content уйдет новый бриф.
    Если там лежит план с отметкой, а новый план под этот бриф не выдать, прежний остается рядом с новым брифом:
    счетчик `plan_stale_brief` (нить генерации по такому плану не запускать, пока клиент не согласует новый; бриф
    придержать нельзя: набор тем строится на новом брифе, из него и берется новый план)."""
    stale = brief_changes and have not in (None, MANUAL)
    try:
        prep = gen.prepare(db, client)
    except gen.GenerationError as exc:
        counts["plan_" + exc.code] += 1
        if stale:
            counts["plan_stale_brief"] += 1
        return None, None
    if prep["plan"]["brief_sha"] != brief_sha:  # план согласован по другому брифу: бриф сменился после согласования
        counts["plan_brief_changed"] += 1
        if stale:
            counts["plan_stale_brief"] += 1
        return None, None
    if have == MANUAL:
        counts["plan_manual"] += 1
        return None, None
    cards = {t["key"]: t for t in prep["plan"]["topics"]}
    given = {r["key"]: (cards.get(r["key"]) or {}).get("ymyl") for r in prep["rows"]}
    try:
        ymyl = gen.check_ymyl(prep["rows"], given)
        if have != prep["plan"]["plan_sha"] and gen.dropped_topics(prep):
            counts["plan_topics_dropped"] += 1  # один частичный план при подготовке, до записи файлов
    except gen.GenerationError as exc:
        counts["plan_" + exc.code] += 1
        if stale:
            counts["plan_stale_brief"] += 1
        return None, None
    if have == prep["plan"]["plan_sha"]:
        return None, have  # правки человека в том же плане сохраняются
    return plan_text(prep, ymyl), None


def _record_transfer(db: Session, client_id, seen: str | None) -> None:
    """После export_public под блокировкой брифа. Выдача файлов сама по себе не означает успешный push. Действует
    последнее событие клиента (подтверждение, его снятие или ручная выгрузка архива)."""
    last = svc.last_plan_transfer(db, client_id)
    if seen is not None:
        if last is None or last.action != svc.PLAN_SEEN or (last.detail or {}).get("plan_sha") != seen:
            access.audit(db, None, svc.PLAN_SEEN, client_id, plan_sha=seen)
    elif last is not None and last.action == svc.PLAN_SEEN:
        # Прежнее подтверждение автоматики больше не действует. Последнюю ручную выдачу архива не отменяем.
        access.audit(db, None, svc.PLAN_MISSING, client_id)


def _next_plan(db: Session, client_id) -> strategy_next.Step:
    """Согласовать готовый план или собрать следующий (strategy_next) до выдачи, чтобы он ушел этим же проходом. Сбой
    канал входа не останавливает: действует прежний план, в журнале только тип ошибки."""
    try:
        step = strategy_next.run(db, client_id)
        db.commit()
        return step
    except Exception as exc:  # noqa: BLE001 - см. выше
        db.rollback()
        log.warning("следующий план статей не подготовлен (%s)", type(exc).__name__)
        return strategy_next.Step(why="error")


def _searches(db: Session, client_id, have: dict, counts: Counter, step: str) -> dict:
    """{файл: текст} по запросам Вебмастера; step: pending или withdrawal. Сбой не останавливает ни бриф, страницы и
    план, ни других клиентов: в журнале только тип ошибки. Не собрали новый файл: прежний все равно проверяется на
    отзыв."""
    files = {}
    for module, code in SEARCHES:
        for name in dict.fromkeys((step, "withdrawal")):
            try:
                with db.begin_nested():
                    text = getattr(module, name)(db, client_id, have.get(module.NAME))
            except Exception as exc:  # noqa: BLE001 - см. выше
                log.warning("запросы Вебмастера не подготовлены (%s, %s)", module.NAME, type(exc).__name__)
                counts[code] += 1
                continue
            if text is not None:
                files[module.NAME] = text
            break
    return files


def improve_text(tasks: list[dict], off: bool = False) -> str:
    """off: клиента не обслуживаем (scripts/wordstat_keys.service_off). Признак лежит в этом файле, потому что его уже
    знают echo-ctl и раннер, а прежний релиз после отката сам заменит его обычным пустым списком."""
    body = {"schema": SCHEMA, "tasks": tasks} | ({"service_off": True} if off else {})
    return json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


def _off(db: Session, client_id) -> bool:
    """Набор тем и статьи этого клиента сервер не примет. Отказы без сайта или имени папки сюда не входят."""
    return (service_hold.service_hold(db, client_id) is not None or brief_mod.deletion_pending(db, client_id)
            or not work_access.allows(db, client_id, "topics"))


def _improve(db: Session, client_id, have: str | None, counts: Counter, served: bool = True,
             off: bool = False) -> str | None:
    """Страницы, которым нужен новый заголовок. Нет заданий, сняли разрешение или клиента не обслуживаем: файл, который
    уже лежит, заменяется пустым списком. Сбой остальному входу не мешает: в журнале только тип ошибки."""
    try:
        with db.begin_nested():
            tasks = page_improve.tasks(db, client_id) if served else []
    except Exception as exc:  # noqa: BLE001 - см. выше
        log.warning("задания на заголовки не подготовлены (%s)", type(exc).__name__)
        counts["improve_error"] += 1
        # пометка остановки у вернувшегося клиента не ждет, пока задания соберутся
        return improve_text([]) if have == sha256(improve_text([], off=True)) else None
    text = improve_text(tasks, off)
    return None if have == sha256(text) or (have is None and not tasks and not off) else text


def _learned(db: Session, client_id, read, code: str, counts: Counter):
    """Вывод из article_review. Сбой остальному входу не мешает: список страниц уйдет без этих отметок,
    в журнале только тип ошибки."""
    try:
        with db.begin_nested():
            return read(db, client_id, now().date())
    except Exception as exc:  # noqa: BLE001 - см. выше
        log.warning("%s: вывод не подготовлен (%s)", code, type(exc).__name__)
        counts[code] += 1
        return None


def _pages_text(db: Session, client: Client, pages: list, counts: Counter) -> str:
    # Дзен повторяет посты Telegram, пока не принял ленту статей
    long_posts = (client.dzen_url is not None and crosspost.enabled(db, client.id, "tg")
                  and not dzen_setup.accepted(db, client))
    at = now()
    hold = page_watch_gate.blocked(db, client.id, at)
    return gen.site_pages_tsv(pages, brief_mod.client_words(db, client.id), hold, long_posts,
                             post_results.standings(db, client.id, at), page_trials.running(db, client.id) is not None,
                             _learned(db, client.id, article_review.found_pages, "found_error", counts),
                             _learned(db, client.id, article_review.works, "works_error", counts),
                             service_package.month_cap(db, client.id)[0])


def _foreign(db: Session, client: Client, manifest: dict) -> bool:
    """Папка с именем клиента в ech-content есть, а что она его, не видно (#1893). Своя: канал уже выдавал файлы этого
    клиента (после выгрузки брифа имя не меняется) или в папке лежит бриф из его журнала выгрузок (архив из админки
    положил человек). Одной выгрузки архива мало: она папок не видит."""
    have = manifest.get(client.slug)
    if have is None or db.scalar(select(PlatformAuditLog.id).where(
            PlatformAuditLog.action == EXPORT, PlatformAuditLog.object_id == str(client.id)).limit(1)) is not None:
        return False
    return db.scalar(select(BriefExport.id).where(
        BriefExport.client_ref == str(client.id), BriefExport.recipient == RECIPIENT,
        BriefExport.sha == have.get("brief-public.md")).limit(1)) is None


def _folder_taken(db: Session, client: Client) -> None:
    """Причина для команды в журнале платформы: один раз на имя, а не каждый час."""
    last = db.scalar(select(PlatformAuditLog.detail).where(
        PlatformAuditLog.action == FOLDER_TAKEN, PlatformAuditLog.object_id == str(client.id))
        .order_by(PlatformAuditLog.id.desc()).limit(1)) or {}
    if last.get("slug") != client.slug:
        access.audit(db, None, FOLDER_TAKEN, client.id, slug=client.slug)


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _each(db: Session, clients, step, failed: set) -> None:
    """step для каждого клиента. Сбой у одного откатывает только его незаписанное и остальных не задерживает: в журнале
    сервера номер клиента, тип ошибки и строка кода. Нет связи с базой: сбой у всех, а запрос следующего прохода
    остановит запуск."""
    for client_id, client in [(c.id, c) for c in clients]:  # после отката объекты перечитываются, номер нужен заранее
        try:
            step(client)
        except Exception as exc:  # noqa: BLE001 - см. выше
            db.rollback()
            at = [f for f in traceback.extract_tb(exc.__traceback__) if "echo_api" in f.filename][-1]
            log.warning("вход клиента %s не подготовлен (%s, %s:%s)", client_id, type(exc).__name__,
                        at.filename.rsplit("/", 1)[-1], at.lineno)
            failed.add(client_id)


def build(db: Session, manifest: dict) -> dict:
    """Что выдать: по каждому клиенту только отсутствующие или устаревшие файлы. Журнал брифа и журнал платформы
    пишутся здесь и коммитятся по клиенту до выдачи (копия, возможно, уже ушла: запись консервативна, повтор строк не
    плодит). Пределы размера: клиент, у которого файл больше MAX_FILE_BYTES, пропускается (счетчик `too_large`), а не
    рушит весь ответ; когда набрано MAX_TOTAL_BYTES, остальные откладываются до следующего запуска (счетчик
    `deferred_size`, журнал брифа для них не пишется). В счетчиках причины отказа клиента сложены в `blocked`: имена
    причин (остановка обслуживания, заявка на удаление) при двух-трех клиентах выдали бы состояние конкретного клиента
    в публичный журнал. Непредвиденный сбой у одного клиента остальных не задерживает (`_each`): новых файлов у
    него нет до следующего запуска, только отзыв запросов, счетчик `client_error`, а запуск workflow в конце красный."""
    counts: Counter = Counter()
    failed: set = set()
    items = []
    total = 0
    served = set()  # клиенты, у которых запросы Вебмастера уже рассмотрены в основном проходе
    stopped = set()  # клиента не обслуживаем: задания на заголовки стираются
    waiting = set()  # клиента обслуживаем, но бриф не готов: по прежнему плану пишут, отметка о запрете нужна и там

    def give(client: Client) -> None:
        nonlocal total
        view = tin.preview(db, client)
        if view["blocked"]:
            counts["blocked"] += 1
            if view["blocked"]["code"] in BRIEF_WAIT:
                waiting.add(client.id)
            else:
                stopped.add(client.id)
            return
        # Случайный slug заменяется читаемым ДО выдачи (решение 825), как в выгрузках админки: папка клиента в
        # ech-content и путь в журнале брифа берутся из slug, а после первой выдачи он уже не меняется.
        # Имя из манифеста занято: такая папка в ech-content может остаться без клиента на сервере. Коммит и без
        # переименования: auto_assign блокирует строку клиента, а ветки с `return` ниже ее не отпустили бы.
        client_slug.auto_assign(db, client.id, taken=manifest.keys())
        db.commit()
        db.refresh(client)  # сессия не сбрасывает объекты на коммите, а имя мог сменить параллельный запрос
        if client_slug.RANDOM_RE.fullmatch(client.slug) and client_slug.blocker(db, client) is None:
            counts["blocked"] += 1  # имя не назначилось после просмотра: первая выдача закрепила бы c-xxxxxxxx
            return
        if _foreign(db, client, manifest):  # имя назначено раньше, при сохранении сайта: папок там не видно
            client_slug.move_from_folder(db, client.id, manifest.keys())
            db.commit()
            db.refresh(client)
            if _foreign(db, client, manifest):
                _folder_taken(db, client)
                db.commit()
                counts["folder_taken"] += 1
                return
        folder = client.slug  # сверенное имя: сбой ниже (rollback) перечитал бы клиента уже с новым
        pages = gen.site_pages(db, client.id)
        if not pages:
            counts["no_pages"] += 1  # бриф за пределы России не уходит, пока темам не с чем сравнивать
            return
        if total >= MAX_TOTAL_BYTES:
            counts["deferred_size"] += 1  # до журнала брифа: файл не выдан, значит и записи нет
            return
        step = _next_plan(db, client.id)
        if step.built is not None:
            counts["next_draft"] += 1
        if step.approved:
            counts["plan_approved"] += 1
        if step.why is not None:
            counts["no_draft_" + step.why] += 1
        have = manifest.get(folder, {})
        full_sha = view["brief"]["full_sha"]
        files: dict = {}
        pages_text = _pages_text(db, client, pages, counts)
        plan, seen = _plan_file(db, client, full_sha, have.get("plan.tsv"), counts,
                                have.get("brief-public.md") != full_sha)
        if _size(pages_text) > MAX_FILE_BYTES or (plan is not None and _size(plan) > MAX_FILE_BYTES):
            counts["too_large"] += 1
            return
        try:
            exported = brief_mod.export_public(db, client.id, full_sha, None, RECIPIENT, once=True)
        except brief_mod.BriefError:  # изменился между просмотром и выгрузкой (гонка) или закрыт заявкой
            db.rollback()
            counts["blocked"] += 1  # причина в публичный журнал не идет: тот же счетчик, что у отказа выше
            return
        db.refresh(client)  # выгрузка брифа держит строку клиента: дальше имя уже не сменить
        if client.slug != folder:
            db.rollback()  # имя сменили, пока готовили файлы: папку нового имени еще не сверяли, до следующего запуска
            counts["blocked"] += 1
            return
        if exported["journaled"]:
            access.audit(db, None, "brief.export", client.id, sha=full_sha, recipient=RECIPIENT,
                         schema=brief_mod.EXPORT_SCHEMA_VERSION, via="content_input")
        if _size(exported["text"]) > MAX_FILE_BYTES:
            db.commit()  # запись журнала уже сделана и консервативна
            counts["too_large"] += 1
            return
        if have.get("brief-public.md") != full_sha:
            files["brief-public.md"] = exported["text"]
        if have.get("site-pages.tsv") != sha256(pages_text):
            files["site-pages.tsv"] = pages_text
        if plan is not None:
            files["plan.tsv"] = plan
        files |= _searches(db, client.id, have, counts, "pending")
        improve = _improve(db, client.id, have.get(IMPROVE), counts)
        if improve is not None:
            files[IMPROVE] = improve
        if files:
            access.audit(db, None, EXPORT, client.id, files=sorted(files))
        # Передачу плана подтверждают план и бриф, лежащие в ech-content; новый список страниц, запросы и
        # задания на заголовки ее не отменяют.
        _record_transfer(db, client.id, None if {"brief-public.md", "plan.tsv"} & set(files) else seen)
        size = sum(_size(t) for t in files.values())
        db.commit()
        served.add(client.id)  # после записи: у клиента со сбоем отзыв запросов рассмотрит второй проход
        if files:
            items.append({"slug": client.slug, "files": files})
            counts["items"] += 1
            total += size
            for name in files:
                counts["file_" + name.split(".")[0].replace("-", "_")] += 1
        else:
            counts["unchanged"] += 1

    _each(db, db.scalars(select(Client).order_by(Client.slug)).all(), give, failed)

    # Отзыв запросов Вебмастера не ждет, пока пропущенного клиента снова начнут обслуживать, а запрет новых статей и
    # его снятие не ждут одобрения брифа.
    def refresh(client: Client) -> None:
        nonlocal total
        if client.id in served or _foreign(db, client, manifest):
            return
        files = _searches(db, client.id, manifest[client.slug], counts, "withdrawal")
        # Заголовки вышедших страниц от брифа не зависят: пустеют у остановленного клиента, а не у ждущего одобрения.
        # Признак остановки кладется и туда, где файла еще не было (#1856).
        off = client.id in stopped and _off(db, client.id)
        # После сбоя неизвестно, обслуживаем ли клиента: лежащая пометка остановки остается, забираются только запросы.
        have_improve = manifest[client.slug].get(IMPROVE)
        if client.id not in failed and (off or have_improve) and (client.id in stopped or total < MAX_TOTAL_BYTES):
            improve = _improve(db, client.id, have_improve, counts, served=client.id not in stopped, off=off)
            if improve is not None:
                files[IMPROVE] = improve
                total += _size(improve)
                access.audit(db, None, EXPORT, client.id, files=[IMPROVE])
        pages = gen.site_pages(db, client.id) if client.id in waiting else []
        old = manifest[client.slug].get("site-pages.tsv")
        if pages and old and total < MAX_TOTAL_BYTES:
            pages_text = _pages_text(db, client, pages, counts)
            if sha256(pages_text) != old and _size(pages_text) <= MAX_FILE_BYTES:
                files["site-pages.tsv"] = pages_text
                total += _size(pages_text)
                access.audit(db, None, EXPORT, client.id, files=["site-pages.tsv"])
        db.commit()
        if files:
            items.append({"slug": client.slug, "files": files})
            counts["items"] += 1
            for name in files:
                counts["file_" + name.split(".")[0].replace("-", "_")] += 1

    _each(db, db.scalars(select(Client).where(Client.slug.in_(manifest)).order_by(Client.slug)).all(), refresh, failed)

    # Клиента в базе уже нет, а отзыв до папки не доехал; имя папки мог занять новый клиент (`_foreign`).
    owners = db.scalars(select(Client).where(Client.slug.in_(manifest))).all()
    gone = set(manifest) - {c.slug for c in owners}

    def newcomer(client: Client) -> None:
        if _foreign(db, client, manifest):
            gone.add(client.slug)

    _each(db, owners, newcomer, failed)
    for slug in sorted(gone):
        if manifest[slug].get(phrases_export.NAME, phrases_export.EMPTY) != phrases_export.EMPTY:
            items.append({"slug": slug, "files": {phrases_export.NAME: phrases_export.WITHDRAWN}})
            counts["items"] += 1
            counts["file_topic_phrases"] += 1
    if failed:
        counts["client_error"] = len(failed)
    return {"schema": SCHEMA, "items": items, "counts": dict(sorted(counts.items()))}


def main(argv=None) -> int:
    """python -m echo_api.content_input run <манифест>: JSON одной строкой в stdout. Код 2: аргументы или манифест."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] != "run":
        print("использование: python -m echo_api.content_input run <файл манифеста>", file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding="utf-8") as f:
            manifest = parse_manifest(f.read())
    except (OSError, UnicodeError, ManifestError) as exc:
        print("манифест не принят: %s" % exc, file=sys.stderr)
        return 2
    from echo_api.database import session_factory

    with session_factory()() as db:
        data = build(db, manifest)
    if not all(COUNT_KEY.fullmatch(k) for k in data["counts"]):
        print("недопустимое имя счетчика", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
