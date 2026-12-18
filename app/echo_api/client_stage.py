"""Этап подключения клиента и состояние четырех источников чисел для админки «Клиенты» (список и карточка).

Только чтение, пакетно: на любое число клиентов фиксированное число запросов. Правила состояния те же, что у
«Здоровья сайта» клиента (`site_health.gate`, `data_old`, проверка прав Вебмастера), но без сборки всей страницы на
каждого клиента. Согласие между списком и карточкой держит тест (`test_client_stage.py`): карточка берет состояние
из `site_health.build`, список из этого модуля, и на общих сценариях они совпадают.

Состояния источника (`STATES`): ok (числа есть и свежие), stale (числа давние), waiting (подключено и выбрано, чисел еще
нет: ждем сбор), todo (подключено, но клиент еще не выбрал счетчик, сайт или ресурс), problem (нужно действие или сбой
сбора), off (не подключено). Нет данных не ноль: у `off` и `waiting` чисел нет, и они ничего не утверждают.

Этапы (`STAGES`) это готовность аналитики: registered (сайта нет), site_added (сайт есть, ни одно подключение не
создано), connecting (подключение начато, счетчик Метрики или сайт Вебмастера не выбраны, права не подтверждены),
analytics_connected (выбраны и счетчик, и сайт Вебмастера, права не опровергнуты). Готовность публикации статей
отдельная (`publish`, состояние `publish_connection.status`) и этап не меняет (решение 926): клиент с подключенной
аналитикой готов к сбору чисел, даже если блог еще не подключен, а неподключенный блог не прячет проблем аналитики.
«Готов к работе» (статус из поручения владельца 18.12, пункт 4; решение 894 п. 7, Issue 915) остается производной
отметкой `ready`: аналитика подключена и публикация работает (connected или manual). Отметка ничего не держит: она
только итог двух готовностей. Строка статуса для приглашений (`status`): ready, иначе этап.
«Приглашен» этапом клиента не является: приглашение живет до регистрации (`client_invites`). Google (Search Console,
GA4) в этапы не входит: он необязателен (решение 802); его состояние показывается отдельно.
"""
import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api import webmaster as wm
from echo_api.models import Client, Connection, Site, SiteMetric

STAGES = ("registered", "site_added", "connecting", "analytics_connected")
SOURCE_KEYS = ("metrika", "webmaster", "gsc", "ga4")
STATES = ("ok", "stale", "waiting", "todo", "problem", "off")
# источник админки -> ключ site_health, по строке которого видны свежесть и сбой
_METRIC = {"metrika": "goals", "webmaster": "search", "gsc": "google_search", "ga4": "google_traffic"}
_WM_ROWS = ("indexing", "search", "diagnostics")
_PUBLISH_READY = ("connected", "manual")  # статьи выходят: сами или клиент ставит их в раздел сайта


def _s(state: str, reason: str | None = None) -> dict:
    return {"state": state, "reason": reason}


def _row_state(key: str, row: SiteMetric | None, site: Site, google: bool) -> dict:
    """Состояние по сохраненной строке сбора выбранного объекта (подключение и выбор уже проверены)."""
    spec = sh.SOURCES[key]
    if row is None or row.subject != sh.subject_of(key, site):
        return _s("waiting", "not_collected_yet")  # строки нет или она про прежний объект: чисел этого объекта нет
    if row.status == "error":
        if google and row.error == "no_rows":
            return _s("waiting", "google_no_rows")  # Google ответил без строк: проверка была, числа нет
        code = row.error if row.error in sh.ERROR_CODES else "error"
        return _s("problem", code)
    if not row.data:
        return _s("waiting", "no_numbers")
    return _s("stale" if sh.data_old(spec, row) else "ok")


def _metrika(site: Site | None, conn, row) -> dict:
    if site is None:
        return _s("off", "site_missing")
    if conn is None or conn.status == "revoked":
        return _s("off", "not_connected")
    if conn.status == "needs_action":
        return _s("problem", conn.reason or "unknown")
    if not site.metrika_counter_id:
        return _s("todo", "counter_not_selected")
    return _row_state("goals", row, site, False)


def _webmaster(site: Site | None, conn, rows: dict) -> dict:
    if site is None:
        return _s("off", "site_missing")
    if conn is None or conn.status == "revoked":
        return _s("off", "not_connected")
    if conn.status == "needs_action":
        return _s("problem", conn.reason or "unknown")
    if not site.webmaster_host_id:
        return _s("todo", "host_not_selected")
    view = wm.view(site)
    if view["host_mismatch"]:
        return _s("problem", "host_mismatch")
    state = view["state"]
    if state is None:
        return _s("waiting", "not_checked_yet")
    if state in ("not_started", "failed"):
        return _s("problem", "verification_failed" if state == "failed" else "verification_needed")
    if state == "checking":
        return _s("waiting", "verification_running")
    if state != "verified":
        return _s("problem", "yandex_error")
    # права подтверждены, но последний сбор мог не получить доступ к сайту (Issue #454): как у кабинета клиента
    subject = sh.norm_subject(site.webmaster_host_id)
    checked = sh._aware(site.wm_checked_at) if site.wm_checked_at else None  # noqa: SLF001 - то же правило, что у клиента
    # «Яндекс не ответил» у подтвержденного сайта это сбой чтения чисел, а не права: только forbidden и not_found
    for code, reason in (("forbidden", "verification_needed"), ("not_found", "host_not_found")):
        for name in _WM_ROWS:
            row = rows.get(name)
            if (row is not None and row.status == "error" and row.error == code and row.subject == subject
                    and (checked is None or sh._aware(row.attempted_at) > checked)):  # noqa: SLF001
                return _s("problem", reason)
    return _row_state("search", rows.get("search"), site, False)


def _google(key: str, site: Site | None, gconn, row) -> dict:
    spec = sh.SOURCES[key]
    if site is None:
        return _s("off", "site_missing")
    if gconn is None or gconn.status == "revoked":
        return _s("off", "google_not_connected")
    if gconn.status == "needs_action":
        return _s("problem", "google_" + (gconn.reason or "unknown"))
    if sh.GOOGLE_NEEDS[spec["needs"]] not in go.granted_set(gconn.scopes):
        return _s("off", "google_scope_not_granted")
    if sh.subject_of(key, site) is None:
        return _s("todo", "gsc_not_selected" if key == "google_search" else "ga4_not_selected")
    state = _row_state(key, row, site, True)
    # Решение 110: свежесть данных Google и факт «Google не вернул строк» видит только клиент. Админу и поддержке
    # остается подключено и выбрано; сбой доступа и ошибки сбора (problem) остаются видны.
    return _s("ok", "google_chosen") if state["state"] in ("ok", "stale", "waiting") else state


def source_states(db: Session, client_ids) -> dict[uuid.UUID, dict]:
    """{client_id: {metrika, webmaster, gsc, ga4: {state, reason}}} одним проходом по таблицам."""
    ids = list(client_ids)
    out: dict[uuid.UUID, dict] = {}
    if not ids:
        return out
    sites = {s.client_id: s for s in db.scalars(select(Site).where(Site.client_id.in_(ids)))}
    conns: dict[tuple, Connection] = {(c.client_id, c.provider): c
                                      for c in db.scalars(select(Connection).where(Connection.client_id.in_(ids)))}
    rows: dict[uuid.UUID, dict[str, SiteMetric]] = defaultdict(dict)
    keys = {"goals", "google_search", "google_traffic", *_WM_ROWS}
    for row in db.scalars(select(SiteMetric).where(SiteMetric.client_id.in_(ids), SiteMetric.source.in_(keys))):
        rows[row.client_id][row.source] = row
    for cid in ids:
        site, mine = sites.get(cid), rows.get(cid, {})
        yandex, google = conns.get((cid, "yandex")), conns.get((cid, "google"))
        out[cid] = {
            "metrika": _metrika(site, yandex, mine.get("goals")),
            "webmaster": _webmaster(site, yandex, mine),
            "gsc": _google("google_search", site, google, mine.get("google_search")),
            "ga4": _google("google_traffic", site, google, mine.get("google_traffic")),
        }
    return out


def _analytics_done(states: dict) -> bool:
    """Счетчик и сайт Вебмастера выбраны, права не опровергнуты: подключено и выбрано, даже если чисел еще нет."""
    return all(states[k]["state"] in ("ok", "stale", "waiting") for k in ("metrika", "webmaster"))


def stage_of(has_site: bool, has_connection: bool, states: dict) -> str:
    """Этап готовности аналитики. Публикация статей в этап не входит (решение 926)."""
    if not has_site:
        return "registered"
    if not has_connection:
        return "site_added"
    if not _analytics_done(states):
        return "connecting"
    return "analytics_connected"


def stages(db: Session, client_ids, publish_state=None) -> dict[uuid.UUID, dict]:
    """{client_id: {stage, sources, publish}} для списка. `publish_state(db, client_id) -> str | None` вызывается у
    каждого клиента с сайтом, независимо от аналитики (решение 926): у клиента без сайта `publish` None."""
    ids = list(client_ids)
    if not ids:
        return {}
    states = source_states(db, ids)
    have_site = set(db.scalars(select(Site.client_id).where(Site.client_id.in_(ids))))
    have_conn = set(db.scalars(select(Connection.client_id).where(Connection.client_id.in_(ids))))
    # сайт отключен владельцем проекта (решение 917): работа стоит, «Готов к работе» не ставим (приемка PR 926, С2)
    site_off = set(db.scalars(select(Client.id).where(Client.id.in_(ids), Client.site_off_at.is_not(None))))
    out = {}
    for cid in ids:
        mine = states[cid]
        publish = publish_state(db, cid) if cid in have_site and publish_state is not None else None
        stage = stage_of(cid in have_site, cid in have_conn, mine)
        ready = is_ready(stage, publish, site_off=cid in site_off)
        out[cid] = {"stage": stage, "sources": mine, "publish": publish, "ready": ready,
                    "status": "ready" if ready else stage}
    return out


def is_ready(stage: str, publish: str | None, site_off: bool = False) -> bool:
    """«Готов к работе»: аналитика подключена и статьи выходят (сами или клиент ставит их сам). Производная отметка.
    Отключенный владельцем сайт (решение 917) не готов: работа по нему стоит, хоть подключения и сохранены."""
    return not site_off and stage == "analytics_connected" and publish in _PUBLISH_READY


# Что делать дальше (карточка): первый невыполненный шаг по порядку, отдельно для аналитики (`next_action`) и для
# публикации статей (`next_publish`, решение 926). who: client (ждем клиента), team (за нами), none (все в порядке).
# Коды переводит экран; новых причин здесь не выдумываем, берем коды источников и публикации.
def next_action(stage: str, sources: dict) -> dict:
    s = {k: v["state"] for k, v in sources.items()}
    r = {k: v["reason"] for k, v in sources.items()}
    if stage == "registered":
        return {"code": "add_site", "who": "client"}
    if s["metrika"] == "off" and s["webmaster"] == "off":
        return {"code": "connect_yandex", "who": "client"}
    if "problem" in (s["metrika"], s["webmaster"]):
        which = "metrika" if s["metrika"] == "problem" else "webmaster"
        return {"code": "fix_" + which, "who": "client", "reason": r[which]}
    if s["metrika"] == "todo":
        return {"code": "pick_counter", "who": "client"}
    if s["webmaster"] == "todo":
        return {"code": "pick_host", "who": "client"}
    if "waiting" in (s["metrika"], s["webmaster"]):
        return {"code": "wait_first_data", "who": "team"}
    if "stale" in (s["metrika"], s["webmaster"]):
        return {"code": "data_stale", "who": "team"}
    if s["gsc"] == "problem" or s["ga4"] == "problem":
        return {"code": "fix_google", "who": "client", "reason": r["gsc"] if s["gsc"] == "problem" else r["ga4"]}
    return {"code": "none", "who": "none"}


def next_publish(has_site: bool, publish: dict | None) -> dict:
    """Следующее действие по публикации статей. Нет сайта: сначала сайт; проверка не прочиталась: unknown (нет данных,
    а не «не подключена»); статьи выходят (сами или клиент ставит их сам): none."""
    if not has_site:
        return {"code": "add_site", "who": "client"}
    state = (publish or {}).get("state")
    if state is None:
        return {"code": "publish_unknown", "who": "team"}
    if state in _PUBLISH_READY:
        return {"code": "none", "who": "none"}
    who = "team" if state == "team_pending" else "client"
    return {"code": "publish_" + state, "who": who, "reason": publish.get("fix") or publish.get("reason")}
