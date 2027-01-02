"""Учет чтения статей (контентная аналитика) в счетчике Метрики клиента: включаем сами (Issue #2193,
docs/SITE-SETUP.md, раздел 4). Раньше это делал человек в настройках Метрики.

Вызывает ночной сбор чтения статей (`article_reading`), пока у клиента есть вышедшие статьи, а счетчик еще не показал ни
одной строки чтения. `ensure` читает настройку, сверяет ее с разметкой вышедшей статьи и, если можно, исправляет.

Правила:
- Пишем только с согласием на действие counter_reading, правом metrika:write и в счетчик этого сайта
  (`site_setup.setting_block`). Иначе ничего не меняем: чего не хватает, скажет карточка «Настройка сайта».
- Меняем одно поле publisher_options. После записи счетчик перечитывается: если изменилось что-то из KEPT, возвращаем
  прежнее, и до разбора человеком (`SIDE_SINCE`) больше ни одному клиенту не пишем, а сбор каждую ночь завершается
  сбоем (`ALARM`).
- Строка журнала `site_setup_op` фиксируется до записи. Исход неизвестен: решает следующее чтение.
- Включили, а настройку потом сменили: это выбор человека, второй раз не пишем. Отказ повторяем через RETRY.
В журнал службы идут только коды."""
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from echo_api import audit_crawl as ac
from echo_api import site_probe, site_setup
from echo_api.collect_budget import Budget
from echo_api.models import SiteSetupOp, now
from echo_api.yandex_api import ApiError, host_of

ACTION = site_setup.READING
JSON_LD, MICRODATA, OPENGRAPH = "json_ld", "microdata", "opengraph"
RETRY = timedelta(days=7)
SIDE = "side_effect"  # запись изменила и другие настройки счетчика
# остановку из-за SIDE снимает человек: разобрал причину и сдвинул это время вперед своим PR
SIDE_SINCE = datetime(2027, 1, 1, tzinfo=UTC)
ALARM = (SIDE, "stopped")  # сбор завершается сбоем каждую ночь, пока остановку не сняли
# что обязано остаться прежним после записи; дополнительные поля просит yandex_api.METRIKA_COUNTER_FULL
KEPT = ("name", "site", "site2", "mirrors", "mirrors2", "goals", "filters", "operations", "code_options", "webvisor",
        "time_zone_name", "time_zone_offset", "visit_threshold", "filter_robots", "autogoals_enabled",
        "counter_flags", "gdpr_agreement_accepted", "permission", "type")
READ_ONLY = ("permission", "type")
READY = ("ready", "changed")  # настройка верная: чтение появится с просмотрами
CERTAIN = ("forbidden", "rejected", "rate_limited", "token_rejected", "not_found")  # счетчик точно не изменен
_META = re.compile(r"<meta\b[^<>]{0,1000}>", re.IGNORECASE)  # с пределом: битая страница не задержит сбор у всех
_OG_TYPE = re.compile(r"\bproperty\s*=\s*[\"']?og:type\b", re.IGNORECASE)
_ARTICLE = re.compile(r"\bcontent\s*=\s*[\"']?article\b", re.IGNORECASE)


def markup(text: str) -> tuple[str, ...]:
    """Виды разметки статьи на странице, лучший первым. Пусто: статьей она не размечена."""
    parser = ac.PageParser()
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, AssertionError):
        pass
    return tuple(kind for kind, found in (
        (JSON_LD, ac.ARTICLE_TYPES & set(ac._ld_types(parser.ld_raw)[0])),
        (MICRODATA, ac.ARTICLE_TYPES & parser.item_types),
        (OPENGRAPH, any(_OG_TYPE.search(tag) and _ARTICLE.search(tag) for tag in _META.findall(text)))) if found)


def _kinds(url: str, hosted, budget: Budget, fetch) -> tuple[str, ...] | None:
    """Разметка вышедшей статьи; None: страницу не прочитали. В нашем блоге она своя, страницу не читаем."""
    host = host_of(url)
    if host in hosted:
        return (JSON_LD,)
    budget.check()
    try:
        page = (fetch or ac.default_fetch(host))(url, ac.PAGE_LIMIT)
    except site_probe.ProbeError:
        return None
    return markup(page.text) if page.status == 200 else None


def _host(counter: dict) -> str | None:
    """Имя сайта, для которого заведен счетчик."""
    site2 = counter.get("site2")
    site = (site2.get("site") if isinstance(site2, dict) else None) or counter.get("site")
    return host_of(site) if isinstance(site, str) else None


def _kept(counter: dict) -> dict:
    return {k: counter[k] for k in KEPT if k in counter}


def _plain(value) -> str:
    """Значение для сравнения: порядок целей и фильтров в ответе смысла не несет."""
    if isinstance(value, list):
        return "[%s]" % ",".join(sorted(map(_plain, value)))
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _print(kept: dict) -> str:
    return hashlib.sha256(_plain([[k, _plain(v)] for k, v in kept.items()]).encode()).hexdigest()


def _last(db, site_id, host: str) -> SiteSetupOp | None:
    return site_setup._last_op(db, site_id, host, ACTION)


def _settle(factory, client_id, subject: str, fits: bool, kept: str) -> bool:
    """Запись, исход которой не узнали: решает то, что показывает счетчик сейчас. True: остальные настройки уже не те,
    что были до записи. Сменил их человек или наша запись, не различить: считаем своей виной."""
    side = False
    with factory() as db:
        for op in db.scalars(select(SiteSetupOp).where(
                SiteSetupOp.client_id == client_id, SiteSetupOp.action == ACTION,
                SiteSetupOp.status.in_(site_setup.OPEN))).all():
            other = op.resource == subject and op.before.get("kept") != kept
            good = fits and op.resource == subject and not other
            site_setup._finish_op(db, op.id, site_setup.OPEN, "done" if good else "failed",
                                  **({} if good else {"error": SIDE if other else "not_applied"}))
            side = side or other
    return side


def _open(factory, client_id, subject: str, before: dict, after: dict):
    """(номер строки журнала, None) или (None, почему не пишем). Согласие, право и остановка клиента перечитываются
    здесь, прямо перед записью."""
    with factory() as db:
        block = site_setup.setting_block(db, client_id, subject, ACTION)
        if block is not None:
            return None, "no_" + block
        if db.scalar(select(SiteSetupOp.id).where(SiteSetupOp.action == ACTION, SiteSetupOp.error == SIDE,
                                                 SiteSetupOp.created_at >= SIDE_SINCE).limit(1)):
            return None, "stopped"
        setup = site_setup.setup_of(db, client_id)
        if setup is None or setup.consent_at is None:
            return None, "no_consent"
        last = _last(db, setup.site_id, setup.host)
        if last is not None and last.resource == subject:
            if last.status == "done":
                return None, "changed_since"
            if last.created_at > now() - RETRY and last.created_at >= setup.consent_at:
                return None, "waiting"
        site_setup._lock_people(db, client_id, setup.consent_by)
        op = SiteSetupOp(client_id=client_id, site_id=setup.site_id, host=setup.host, action=ACTION, status="sent",
                         resource=subject, before=before, after=after, actor_user_id=setup.consent_by,
                         actor_role="client")
        db.add(op)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return None, "waiting"
        return op.id, None


def _finish(factory, op_id, status: str, **values) -> None:
    with factory() as db:
        site_setup._finish_op(db, op_id, site_setup.OPEN, status, **values)


def ensure(factory, client_id, api, token: str, subject: str, url: str, hosted, budget: Budget, fetch=None) -> str:
    """Итог словом: ready (настройка верная), changed (исправили), остальное: почему не исправили. url: последняя
    вышедшая статья. Отказ чтения счетчика поднимается (ApiError)."""
    counter_id = int(subject)
    budget.check()
    was = api.metrika_reading_settings(token, counter_id)
    kinds = _kinds(url, hosted, budget, fetch)
    if kinds is None:
        return "page_unread"
    fits = was["on"] is True and was["schema"] in kinds
    raw = was["counter"]
    kept = _print(_kept(raw))
    if _settle(factory, client_id, subject, fits, kept):
        return SIDE
    if fits:
        return "ready"
    if not kinds:
        return "no_markup"
    if was["on"] is None:  # поля в ответе нет: чего не видим, того не меняем
        return "unknown"
    with factory() as db:
        setup = site_setup.setup_of(db, client_id)
        host = setup.host if setup is not None else None
    if host is None:
        return "no_consent"
    if _host(raw) != host:
        return "other_address"
    # слово берем в том написании, в котором его назвала сама Метрика
    want = next((o for kind in kinds for o in was["options"] if o.lower() == kind), None)
    if want is None:
        return "no_option"
    op_id, why = _open(factory, client_id, subject, {"on": was["on"], "schema": was["schema"], "kept": kept},
                       {"on": True, "schema": want.lower()})
    if op_id is None:
        return why
    try:
        api.metrika_update_counter(token, counter_id, {"publisher_options": {"enabled": True, "schema": want}})
    except ApiError as e:
        _finish(factory, op_id, "failed" if e.code in CERTAIN else "unknown", error=e.code)
        return "failed_" + e.code
    try:
        got = api.metrika_reading_settings(token, counter_id)
    except ApiError as e:
        _finish(factory, op_id, "unknown", error=e.code)
        return "failed_" + e.code
    before, after = _kept(raw), _kept(got["counter"])
    lost = {k: v for k, v in before.items() if k not in after or _plain(after[k]) != _plain(v)}
    if lost:
        return _restore(factory, api, token, counter_id, op_id, before, lost)
    if got["on"] is not True or got["schema"] != want.lower():
        _finish(factory, op_id, "failed", error="not_applied")
        return "failed_not_applied"
    _finish(factory, op_id, "done")
    return "changed"


def _restore(factory, api, token: str, counter_id: int, op_id, before: dict, lost: dict) -> str:
    """Запись задела другие настройки: возвращаем их и останавливаем такие записи у всех (`_open`)."""
    back = False
    try:
        api.metrika_update_counter(token, counter_id, {k: v for k, v in before.items() if k not in READ_ONLY})
        got = _kept(api.metrika_reading_settings(token, counter_id)["counter"])
        back = all(k in got and _plain(got[k]) == _plain(v) for k, v in lost.items())
    except ApiError:
        pass
    _finish(factory, op_id, "failed", error=SIDE, before={"changed": sorted(lost), "restored": back,
                                                          **({} if back else {"values": lost})})
    return SIDE
