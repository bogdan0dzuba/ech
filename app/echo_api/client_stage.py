"""Этап подключения клиента и состояние четырех источников чисел для админки «Клиенты» (список и карточка).

Только чтение, пакетно: на любое число клиентов фиксированное число запросов. Правила состояния те же, что у
«Здоровья сайта» клиента (`site_health.gate`, `data_old`, проверка прав Вебмастера), но без сборки всей страницы на
каждого клиента. Согласие между списком и карточкой держит тест (`test_client_stage.py`): карточка берет состояние
из `site_health.build`, список из этого модуля, и на общих сценариях они совпадают.

Состояния источника (`STATES`, решение 946): ok (данные поступают, свежие), stale (данные поступают, но давние),
waiting (подключено и выбрано, данные ожидаются: сбора еще не было), no_visits (подключено, проверка была, визитов за
период анализа нет: это не сбой, решение 876), todo (подключено, но клиент еще не выбрал счетчик, сайт или ресурс),
reauth (нужно заново разрешить доступ: подключение отозвано сервисом или токен отклонен), problem (нужно другое действие
клиента: права на сайт, сайт или счетчик пропал), error (техническая ошибка сбора, разбираемся мы), off (не подключено).
Нет данных не ноль: у `off`, `waiting` и `no_visits` чисел нет, и они ничего не утверждают. Нулевые показатели и
короткая история сами по себе не ошибка. Рядом с состоянием: причина (`reason`), дата последней проверки
(`checked_at`, что проверяли: `checked` data или access) и у Метрики `fresh_visits` (есть ли визиты в оперативных числах
последних дней, решение 937: окно анализа кончается раньше сегодняшнего дня).

Этапы (`STAGES`) это готовность аналитики: registered (сайта нет), site_added (сайт есть, ни одно подключение не
создано), connecting (подключение начато, счетчик Метрики или сайт Вебмастера не выбраны, права не подтверждены),
analytics_connected (выбраны счетчик и сайт Вебмастера, права не под сомнением). Готовность публикации статей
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
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api import webmaster as wm
from echo_api.models import Client, Connection, Site, SiteMetric, SiteMetricHistory, SiteSetup, now
from echo_api.yandex_api import host_of

STAGES = ("registered", "site_added", "connecting", "analytics_connected")
SOURCE_KEYS = ("metrika", "webmaster", "gsc", "ga4")
STATES = ("ok", "stale", "waiting", "no_visits", "todo", "reauth", "problem", "error", "off")
REQUIRED = ("metrika", "webmaster")  # GSC и GA4 необязательны (решение 802): их сбой не делает клиента проблемным
# Состояния, в которых источник подключен и выбран: для этапа это «подключено», даже если чисел нет. Техническая
# ошибка сбора (error) тоже: счетчик выбран и доступ есть, разбираемся мы; ночной сбой Яндекса не снимает «аналитика
# подключена» и «Готов к работе» (приемка PR 946, «сломай» С4). Кроме ошибки с отметкой `unproven`: проверка прав
# Вебмастера не дала понятного ответа, а права на этот сайт еще ничем не подтверждены (Issue #965)
CONNECTED = ("ok", "stale", "waiting", "no_visits", "error")
ATTENTION = ("reauth", "problem", "error")  # нужно действие: клиента (reauth, problem) или наше (error)


def needs_attention(state: dict) -> bool:
    """Нужно действие по источнику. Разовая техническая ошибка при недавних числах (grace) не в счет."""
    return state["state"] in ATTENTION and not state.get("grace")
# Коды сбоя сбора по смыслу: доступ отклонен (разрешить заново), объект пропал (действие клиента), остальное техника
_REAUTH_CODES = frozenset({"token_rejected", "forbidden", "scope_missing"})
_CLIENT_CODES = frozenset({"not_found"})
# Техническая ошибка при прежних числах, полученных не раньше этого срока, считается разовой (приемка PR 946, Н3):
# значок желтый, «Нужно внимание» не ставится; сбор повторится сам. Дольше: ошибка держится, нужно разобраться.
ERROR_GRACE = timedelta(hours=36)
# источник админки -> ключ site_health, по строке которого видны свежесть и сбой
_METRIC = {"metrika": "goals", "webmaster": "search", "gsc": "google_search", "ga4": "google_traffic"}
_WM_ROWS = ("indexing", "search", "diagnostics")
_PUBLISH_READY = ("connected", "manual")  # статьи выходят: сами или клиент ставит их в раздел сайта


def _iso(value) -> str | None:
    return sh._aware(value).isoformat() if value is not None else None  # noqa: SLF001 - то же приведение пояса


def _s(state: str, reason: str | None = None, checked_at=None, checked: str | None = None) -> dict:
    """Состояние источника: код, причина, когда последний раз проверяли и что (data: сбор чисел, access: доступ)."""
    return {"state": state, "reason": reason, "checked_at": _iso(checked_at),
            "checked": checked if checked_at else None}


def _conn_checked(conn):
    return (conn.checked_at or conn.updated_at) if conn is not None else None


def _row_state(key: str, row: SiteMetric | None, site: Site, google: bool) -> dict:
    """Состояние по сохраненной строке сбора выбранного объекта (подключение и выбор уже проверены)."""
    spec = sh.SOURCES[key]
    if row is None or row.subject != sh.subject_of(key, site):
        return _s("waiting", "not_collected_yet")  # строки нет или она про прежний объект: чисел этого объекта нет
    at = row.attempted_at
    if row.status == "error":
        if row.error == "no_rows":
            if google:
                return _s("waiting", "google_no_rows", at, "data")  # Google ответил без строк: проверка была
            # Метрика за окно анализа не насчитала визитов (решение 876): подключено, проверено, визитов нет. Не сбой:
            # счетчик мог встать недавно, окно анализа кончается за несколько дней до сегодня (решение 937)
            return _s("no_visits", sh.NO_ROWS_REASON.get(key, "no_rows"), at, "data")
        if row.error in sh.WM_NOT_READY:  # данных по сайту у Яндекса еще нет: это ожидание, а не сбой
            # числа были, а теперь сайта нет в поиске: он мог закрыться от поиска, это требует внимания
            if not row.data or row.error != "wm_not_indexed":
                return _s("waiting", row.error, at, "data")
        code = row.error if row.error in sh.ERROR_CODES else "error"
        if code in _REAUTH_CODES:
            return _s("reauth", code, at, "data")
        if code in _CLIENT_CODES:
            return _s("problem", code, at, "data")
        out = _s("error", code, at, "data")
        # разовый сбой: числа того же объекта есть и получены недавно (record_error оставляет их дату в fetched_at)
        # срок считается от сейчас, а не от последней попытки: остановленный сбор не держит значок желтым вечно
        out["grace"] = bool(row.data) and now() - sh._aware(row.fetched_at) <= ERROR_GRACE  # noqa: SLF001
        return out
    if not row.data:
        return _s("waiting", "no_numbers", at, "data")
    return _s("stale" if sh.data_old(spec, row) else "ok", None, at, "data")


def _reauth(conn, prefix: str = "") -> dict:
    """Подключение помечено «нужно действие» (токен отклонен, продление не удалось, права урезаны): только клиент
    может заново разрешить доступ. Дата: последняя проверка подключения."""
    return _s("reauth", prefix + (conn.reason or "unknown"), _conn_checked(conn), "access")


def _metrika(site: Site | None, conn, row, fresh: bool | None = None) -> dict:
    if site is None:
        return _s("off", "site_missing")
    if conn is None or conn.status == "revoked":
        return _s("off", "not_connected")
    if conn.status == "needs_action":
        out = _reauth(conn)
    elif not site.metrika_counter_id:
        return _s("todo", "counter_not_selected")
    else:
        out = _row_state("goals", row, site, False)
    out["fresh_visits"] = fresh  # True/False по оперативным числам, None: их нет (не собирались или выключены)
    return out


def _webmaster(site: Site | None, conn, rows: dict) -> dict:
    if site is None:
        return _s("off", "site_missing")
    if conn is None or conn.status == "revoked":
        return _s("off", "not_connected")
    if conn.status == "needs_action":
        return _reauth(conn)
    if not site.webmaster_host_id:
        return _s("todo", "host_not_selected")
    view = wm.view(site)
    at = site.wm_checked_at  # последняя проверка прав на сайт
    if view["host_mismatch"]:
        return _s("problem", "host_mismatch", at, "access")
    state = view["state"]
    subject = sh.norm_subject(site.webmaster_host_id)
    if state in ("not_started", "failed"):
        return _s("problem", "verification_failed" if state == "failed" else "verification_needed", at, "access")
    # последний сбор мог не получить доступ к сайту (Issue #454): как у кабинета клиента, при любом ответе о правах
    checked = sh._aware(site.wm_checked_at) if site.wm_checked_at else None  # noqa: SLF001 - то же правило, что у клиента
    since = None if state == "verified" or conn.attempt_at is None else sh._aware(conn.attempt_at)  # noqa: SLF001
    # «Яндекс не ответил» у подтвержденного сайта это сбой чтения чисел, а не права: только forbidden и not_found
    for code, reason in (("forbidden", "verification_needed"), ("not_found", "host_not_found")):
        for name in _WM_ROWS:
            row = rows.get(name)
            if (row is not None and row.status == "error" and row.error == code and row.subject == subject
                    and (checked is None or sh._aware(row.attempted_at) > checked)  # noqa: SLF001
                    and (since is None or sh._aware(row.attempted_at) >= since)):  # noqa: SLF001
                return _s("problem", reason, row.attempted_at, "data")
    if state == "verified":
        return _row_state("search", rows.get("search"), site, False)
    # права не подтверждены и не опровергнуты: этап закрывают только числа (`_rights_seen`, Issue #1447, #1450)
    if state is None:
        out = _s("waiting", "not_checked_yet")
    elif state == "checking":
        out = _s("waiting", "verification_running", at, "access")
    else:
        out = _s("error", "yandex_error", at, "access")  # Яндекс не сказал о правах ничего понятного: техника
    out["unproven"] = not _rights_seen(conn, rows, subject)
    return out


def _rights_seen(conn, rows: dict, subject: str) -> bool:
    """Подтверждены ли права числами, когда сама проверка прав ничего не говорит: есть числа этого сайта, собранные при
    нынешнем доступе Яндекса (повторная проверка их не снимает), и сбор с тех пор не получал отказ по этому сайту.
    Числа, собранные до переподключения, о правах нынешнего аккаунта не говорят (Issue #1450)."""
    mine = [r for r in map(rows.get, _WM_ROWS) if r is not None and r.subject == subject]
    if any(r.status == "error" and r.error in ("forbidden", "not_found") for r in mine):
        return False
    since = conn.attempt_at
    return any(r.data and (since is None or sh._aware(r.fetched_at) >= sh._aware(since))  # noqa: SLF001
               for r in mine)


def _google(key: str, site: Site | None, gconn, row) -> dict:
    spec = sh.SOURCES[key]
    if site is None:
        return _s("off", "site_missing")
    if gconn is None or gconn.status == "revoked":
        return _s("off", "google_not_connected")
    if gconn.status == "needs_action":
        return _reauth(gconn, "google_")
    if sh.GOOGLE_NEEDS[spec["needs"]] not in go.granted_set(gconn.scopes):
        return _s("off", "google_scope_not_granted")
    if sh.subject_of(key, site) is None:
        return _s("todo", "gsc_not_selected" if key == "google_search" else "ga4_not_selected")
    state = _row_state(key, row, site, True)
    # Решение 110: свежесть данных Google, дата сбора и факт «Google не вернул строк» видит только клиент. Админу и
    # поддержке остается подключено и выбрано с датой проверки доступа; сбой доступа и ошибки сбора остаются видны.
    if state["state"] in ("ok", "stale", "waiting"):
        return _s("ok", "google_chosen", _conn_checked(gconn), "access")
    # grace считается по дате чисел Google: админу ее не раскрываем (решение 110); GSC и GA4 «Нужно внимание» не ставят
    return {**state, "checked_at": _iso(_conn_checked(gconn)), "checked": "access" if _conn_checked(gconn) else None,
            "grace": False}


def _fresh_visits(db: Session, ids: list, sites: dict) -> dict:
    """{client_id: True/False}: есть ли визиты в оперативных числах Метрики последних дней (решение 937) по нынешнему
    счетчику. Нет строк: клиента нет в ответе (не собирались). Только признак, чисел наружу не идет."""
    from echo_api import fresh_numbers as fn  # оперативные числа: grain fresh в истории

    out: dict = {}
    if not fn.enabled():
        return out  # оперативный сбор выключен: прежние строки не обновляются, на них не опираемся
    # только окно кабинета клиента (последние FRESH_DAYS по Москве): строки старше остаются при сбое сбора и
    # говорили бы о визитах двухмесячной давности как о свежих (приемка PR 946, С2)
    first, _last = fn.window(fn._today())  # noqa: SLF001 - то же окно, что у fresh_numbers.view
    q = select(SiteMetricHistory.client_id, SiteMetricHistory.subject, SiteMetricHistory.data).where(
        SiteMetricHistory.client_id.in_(ids), SiteMetricHistory.source == "goals",
        SiteMetricHistory.grain == fn.GRAIN, SiteMetricHistory.day >= first)
    for cid, subject, data in db.execute(q):
        site = sites.get(cid)
        if site is None or subject != sh.subject_of("goals", site):
            continue  # числа прежнего счетчика
        visits = (data or {}).get("visits") if isinstance(data, dict) else None
        out[cid] = out.get(cid, False) or (isinstance(visits, (int, float)) and visits > 0)
    return out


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
    fresh = _fresh_visits(db, ids, sites)
    for cid in ids:
        site, mine = sites.get(cid), rows.get(cid, {})
        yandex, google = conns.get((cid, "yandex")), conns.get((cid, "google"))
        out[cid] = {
            "metrika": _metrika(site, yandex, mine.get("goals"), fresh.get(cid)),
            "webmaster": _webmaster(site, yandex, mine),
            "gsc": _google("google_search", site, google, mine.get("google_search")),
            "ga4": _google("google_traffic", site, google, mine.get("google_traffic")),
        }
    return out


def _analytics_done(states: dict) -> bool:
    """Счетчик и сайт Вебмастера выбраны, и права на сайт ничем не поставлены под сомнение (`unproven`, см.
    `_webmaster`): подключено и выбрано, даже если чисел еще нет."""
    return all(states[k]["state"] in CONNECTED and not states[k].get("unproven") for k in REQUIRED)


def stage_of(has_site: bool, has_connection: bool, states: dict) -> str:
    """Этап готовности аналитики. Публикация статей в этап не входит (решение 926)."""
    if not has_site:
        return "registered"
    if not has_connection:
        return "site_added"
    if not _analytics_done(states):
        return "connecting"
    return "analytics_connected"


def stages(db: Session, client_ids, publish_states=None) -> dict[uuid.UUID, dict]:
    """{client_id: {stage, sources, publish, setup}} для списка. `publish_states` (`publish_connection.states`)
    вызывается один раз для клиентов с сайтом, независимо от аналитики (решение 926): без сайта `publish` None."""
    ids = list(client_ids)
    if not ids:
        return {}
    states = source_states(db, ids)
    have_site, verified = {}, set()
    for cid, url, wm_state in db.execute(
            select(Site.client_id, Site.url, Site.wm_state).where(Site.client_id.in_(ids))):
        have_site[cid] = url
        if wm_state == "VERIFIED":
            verified.add(cid)
    # идущая настройка нынешнего сайта (решение 1247): что ей сейчас нужно от человека. Прежний адрес не в счет
    # verified: права на сайт были подтверждены, заново настройка их не проверяет. expired: перестала смотреть
    setups = {cid: {"needs": needs or [], "expired": state == "expired", "verified": cid in verified}
              for cid, host, needs, state in db.execute(
        select(SiteSetup.client_id, SiteSetup.host, SiteSetup.needs, SiteSetup.status).where(
            SiteSetup.client_id.in_(ids), SiteSetup.status.in_(("active", "expired"))))
        if cid in have_site and host_of(have_site[cid]) == host}
    have_conn = set(db.scalars(select(Connection.client_id).where(Connection.client_id.in_(ids))))
    # сайт отключен владельцем проекта (решение 917): работа стоит, «Готов к работе» не ставим (приемка PR 926, С2)
    site_off = set(db.scalars(select(Client.id).where(Client.id.in_(ids), Client.site_off_at.is_not(None))))
    published = publish_states(db, [i for i in ids if i in have_site]) if publish_states is not None else {}
    out = {}
    for cid in ids:
        mine, publish = states[cid], published.get(cid)
        stage = stage_of(cid in have_site, cid in have_conn, mine)
        ready = is_ready(stage, publish, site_off=cid in site_off)
        out[cid] = {"stage": stage, "sources": mine, "publish": publish, "ready": ready,
                    "status": "ready" if ready else stage, "setup": setups.get(cid)}
    return out


def is_ready(stage: str, publish: str | None, site_off: bool = False) -> bool:
    """«Готов к работе»: аналитика подключена и статьи выходят (сами или клиент ставит их сам). Производная отметка.
    Отключенный владельцем сайт (решение 917) не готов: работа по нему стоит, хоть подключения и сохранены."""
    return not site_off and stage == "analytics_connected" and publish in _PUBLISH_READY


# Что делать дальше (карточка): первый невыполненный шаг по порядку, отдельно для аналитики (`next_action`) и для
# публикации статей (`next_publish`, решение 926). who: client (ждем клиента), team (за нами), none (все в порядке).
# Коды переводит экран; новых причин здесь не выдумываем, берем коды источников и публикации.
#
# Идущая настройка сайта (`setup`, `site_setup.needs`) знает причину точнее состояния источников: «счетчик не выбран» у
# пустого аккаунта это «подтвердите, что доступ дал клиент», а не поиск счетчика (Issue #1206). Код `site_setup`,
# причина в `reason`; `urgent`: без этого шага аналитики не будет. `setup_running`: человек не нужен.
_SETUP_SELF = ("counter_unknown",)  # настройка разберется сама
_SETUP_LATER = ("blog_old_counter",)  # о блоге говорим, когда на самом сайте визиты есть
_SETUP_PAST = ("connect_yandex",)  # доступ виден по подключению: отметка прошлого прохода устарела
_SETUP_CLIENT = ("write_consent", "install_code", "webmaster_other_code", "install_plugin", "allow_plugin",
                 "reconnect_wordpress", "approve_repo_pr")  # делает клиент или тот, кто ведет его сайт
_RIGHTS = ("verification_needed", "verification_failed")


def _rights_by_setup(setup: dict, wm_row: dict) -> bool:
    """Права на сайт в Вебмастере подтверждает настройка. Уже подтвержденные и потерянные она не проверяет."""
    return wm_row["reason"] in _RIGHTS and not setup.get("verified")


def _setup_step(setup: dict | None, sources: dict) -> dict | None:
    """Шаг идущей настройки сайта. None: настройка не идет или ей ничего не нужно, действует общий порядок."""
    if setup is None:
        return None
    counter, wm_row = sources["metrika"]["state"] == "todo", sources["webmaster"]
    waits = counter or wm_row["state"] == "todo" or (wm_row["state"] == "problem" and _rights_by_setup(setup, wm_row))
    if setup.get("expired"):  # за 30 дней не закончилась и больше не смотрит: продолжить может только сотрудник
        return {"code": "site_setup", "who": "team", "reason": "expired", "urgent": True} if waits else None
    needs = [n for n in setup["needs"] if n["code"] not in _SETUP_PAST]
    for need in needs:
        if need["code"] in _SETUP_SELF or need["code"] in _SETUP_LATER and sources["metrika"]["state"] == "no_visits":
            continue
        if need["code"] == "reconnect_yandex":  # токен отвергнут, а подключение еще числится рабочим
            return {"code": "reconnect_metrika", "who": "client", "reason": None}
        if need["code"] == "choose_counter":  # подходящих счетчиков правда несколько
            if counter:
                return {"code": "pick_counter", "who": "client"}
            continue
        who = "client" if need["code"] in _SETUP_CLIENT or need.get("link") else "team"
        by_link = need["code"] == "write_consent" or bool(need.get("link"))
        return {"code": "site_setup", "who": who, "reason": need["code"], "urgent": waits, "by_link": by_link}
    return {"code": "setup_running", "who": "team"} if waits else None


def next_action(stage: str, sources: dict, setup: dict | None = None) -> dict:
    s = {k: v["state"] for k, v in sources.items()}
    r = {k: v["reason"] for k, v in sources.items()}
    if stage == "registered":
        return {"code": "add_site", "who": "client"}
    if s["metrika"] == "off" and s["webmaster"] == "off":
        return {"code": "connect_yandex", "who": "client"}
    step = _setup_step(setup, sources)
    for state, code in (("reauth", "reconnect_"), ("problem", "fix_")):
        if state in (s["metrika"], s["webmaster"]):
            which = "metrika" if s["metrika"] == state else "webmaster"
            if setup and state == "problem" and which == "webmaster" \
                    and _rights_by_setup(setup, sources[which]):
                break  # права подтверждает настройка: называем ее шаг
            return {"code": code + which, "who": "client", "reason": r[which]}
    if step:
        return step
    if s["metrika"] == "todo":
        return {"code": "pick_counter", "who": "client"}
    if s["webmaster"] == "todo":
        return {"code": "pick_host", "who": "client"}
    # данных нет у самого Яндекса: это может длиться неделями и не заслоняет то, что можно сделать сейчас
    not_ready = r["webmaster"] in sh.WM_NOT_READY
    if s["metrika"] == "error" or (s["webmaster"] == "error" and not not_ready):
        which = "metrika" if s["metrika"] == "error" else "webmaster"
        return {"code": "tech_error_" + which, "who": "team", "reason": r[which]}
    if s["metrika"] == "waiting" or (s["webmaster"] == "waiting" and not not_ready):
        return {"code": "wait_first_data", "who": "team"}
    if s["metrika"] == "no_visits":
        # визиты в последних днях есть: окно анализа их еще не включило, ждать; нет и их: проверить счетчик на сайте
        if sources["metrika"].get("fresh_visits"):
            return {"code": "visits_delayed", "who": "none", "reason": r["metrika"]}
        return {"code": "check_counter", "who": "client", "reason": r["metrika"]}
    if "stale" in (s["metrika"], s["webmaster"]):
        return {"code": "data_stale", "who": "team"}
    if not_ready:
        return {"code": "wait_first_data", "who": "team", "reason": r["webmaster"]}
    for key in ("gsc", "ga4"):  # необязательные: после всего обязательного
        if s[key] in ("reauth", "problem"):
            return {"code": "fix_google", "who": "client", "reason": r[key]}
    for key in ("gsc", "ga4"):
        if s[key] == "error":
            return {"code": "tech_error_google", "who": "team", "reason": r[key]}
    return {"code": "none", "who": "none"}


def next_publish(has_site: bool, publish: dict | None) -> dict:
    """Следующее действие по публикации статей. Нет сайта: сначала сайт; проверка не прочиталась: unknown (нет данных,
    а не «не подключена»); статьи выходят (сами или клиент ставит их сам): none."""
    if not has_site:
        return {"code": "add_site", "who": "client"}
    publish = publish or {}
    state = publish.get("state")
    if state is None:
        return {"code": "publish_unknown", "who": "team"}
    if state in _PUBLISH_READY:
        return {"code": "none", "who": "none"}
    # формат статей ждет клиента (`repo_access.format_wait`): confirm, он подтверждает предложение; article, на сайте
    # нет ни одной статьи. Команде тут ждать нечего, хотя статус подключения остается team_pending (Issue #1802)
    wait = publish.get("format_wait")
    if publish.get("reason") == "format_pending" and wait in ("confirm", "article"):
        return {"code": "publish_action_required", "who": "client", "reason": "format_" + wait}
    who = "team" if state == "team_pending" else "client"
    return {"code": "publish_" + state, "who": who, "reason": publish.get("fix") or publish.get("reason")}
