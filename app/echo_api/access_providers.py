"""Подключение сервисов по ссылке (решение 1241): что просим у сервиса, что берем из ответа и что сохраняем.

Два шага, чтобы не держать строки базы во время сетевых вызовов: `fetch` только ходит в сервис, `save` только пишет.
State, привязку браузера и права сотрудника проверяет маршрут (`access_routes`). Прав сверх обычного подключения не
просим: тот же набор, что у кнопок кабинета (решение 1044), личность в Google не запрашиваем (решение 100, п. 3).
Право создать счетчик (`metrika:write`) просим только у клиента, который нажал кнопку с этими словами: вместе с
`write_consent_at` выданное право и есть его согласие на счетчик (решение 1284).
"""
import hmac
import time
import urllib.parse
from dataclasses import dataclass, field, replace

from sqlalchemy import or_, select

from echo_api import auth_service, connections, lead_goals, site_check
from echo_api import google_oauth as g
from echo_api import resource_match as match
from echo_api import webmaster as wm
from echo_api import yandex_oauth as y
from echo_api.google_api import MAX_ITEMS as GOOGLE_MAX_ITEMS
from echo_api.google_api import MAX_STREAM_LOOKUPS, gsc_exact, gsc_matches, gsc_order, gsc_part
from echo_api.google_api import ApiError as GoogleApiError
from echo_api.models import AppUser, Site, now
from echo_api.yandex_api import MAX_ITEMS as YANDEX_MAX_ITEMS
from echo_api.yandex_api import ApiError as YandexApiError
from echo_api.yandex_api import host_of

PROBE_WAIT = 15  # секунд ждать чужую или уже идущую проверку сайта: человек ждет страницу


class AccessError(y.OAuthError):
    """Подключение по ссылке не состоялось. reason из `access_invites.REASONS`: слова для клиента и сотрудника."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Found:
    """Ответ сервиса до сверки с базой. Список None: сервис не ответил, это не «ресурсов нет»."""

    tokens: y.Tokens = field(repr=False)
    uid: str
    lists: dict[str, list | None] = field(repr=False)
    site_known: bool = True  # False: сайт сейчас проверяется, какой на нем код GA4, пока неизвестно (`look_at_site`)


def start(provider, state, counter=False, add=False):
    """Адрес согласия с одноразовым state, созданным и сохраненным маршрутом. counter: просим и право на счетчик.
    add: просим Google и права добавить сайт в Search Console."""
    if provider == "yandex":
        params = {"client_id": y._env("YANDEX_CLIENT_ID"), "redirect_uri": y.REDIRECT_URI,
                  "scope": " ".join(y.SCOPES), "force_confirm": "yes"}
        if counter:
            params["optional_scope"] = y.WRITE_SCOPE  # можно отказаться, подключение останется рабочим
        endpoint = y.AUTHORIZE_URL
    else:
        scopes = g.requested_scopes()
        if not g.configured() or not scopes:
            raise y.OAuthError("Google не настроен")
        if add and g.add_enabled():
            scopes = g.with_add(scopes)
        params = {"client_id": y._env("GOOGLE_CLIENT_ID"), "redirect_uri": g.REDIRECT_URI, "scope": " ".join(scopes),
                  "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false"}
        endpoint = g.AUTHORIZE_URL
    return endpoint + "?" + urllib.parse.urlencode({"response_type": "code", "state": state, **params})


def _read(call, token):
    try:
        return call(token)
    except (YandexApiError, GoogleApiError):
        return None


def _google_lists(tokens, api):
    granted = g.granted_set(tokens.scope) if tokens.scope is not None else set(g.SCOPES)
    return {name: _read(call, tokens.access_token) if scope in granted else [] for name, call, scope in (
        ("gsc_site_url", api.gsc_sites, g.GSC_SCOPE), ("ga4_property_id", api.ga4_properties, g.GA4_SCOPE))}


def fetch(provider, code, gateway, api, counter=False) -> Found:
    """Обменять код и прочитать списки ресурсов. База не нужна. counter: право на счетчик просили (`start`)."""
    try:
        if provider == "yandex":
            tokens = gateway.exchange_code(code, required=y.BASE_SCOPES)
            if tokens.scope is None and counter:  # при полной выдаче Яндекс scope не присылает: дано все, что просили
                tokens.scope = " ".join((*y.SCOPES, y.WRITE_SCOPE))
            uid = gateway.user_info(tokens.access_token).uid
            lists = {"metrika_counter_id": _read(api.metrika_counters, tokens.access_token),
                     "webmaster_host_id": _read(api.webmaster_hosts, tokens.access_token)}
        else:
            # пустое согласие не отзываем: у этого аккаунта могут быть подключены другие сайты (google_oauth)
            tokens, uid = gateway.exchange_code(code, revoke_missing=False), ""
            lists = _google_lists(tokens, api)
    except y.ScopesMissing:
        raise AccessError("scopes") from None
    except y.OAuthError:
        raise AccessError("unavailable") from None
    if all(items is None for items in lists.values()):
        raise AccessError("unavailable")
    return Found(tokens, uid, lists)


def exclusive_ga4(prop, domain):
    streams = prop.get("streams")
    return bool(domain and streams) and all(host_of(s.get("uri")) == domain for s in streams)


_KEYS = {"metrika_counter_id": "id", "webmaster_host_id": "host_id", "gsc_site_url": "site_url",
         "ga4_property_id": "property_id"}


_FIELDS = {"metrika": "metrika_counter_id", "webmaster": "webmaster_host_id", "gsc": "gsc_site_url",
           "ga4": "ga4_property_id"}  # часть ответа discover: поле сайта


def _cut(name, items):
    """Список дошел до предела чтения: чего в нем нет, то могло остаться за пределом."""
    return len(items) >= (YANDEX_MAX_ITEMS if name in ("metrika_counter_id", "webmaster_host_id") else GOOGLE_MAX_ITEMS)


def _gap(name, items):
    """Почему по списку нельзя сказать «ресурса сайта в аккаунте нет». None: список полный."""
    if items is None:
        return "unavailable"
    unread = name == "ga4_property_id" and any(p.get("streams") is None for p in items)
    if _cut(name, items) or (unread and len(items) > MAX_STREAM_LOOKUPS):
        return "too_many"
    return "unavailable" if unread else None


def _keeps(name, items, chosen):
    """Прежний выбор остается, хотя подходящим его не назвать: он за пределом списка или его потоки не прочитались."""
    if items is None:
        raise AccessError("unavailable")
    item = next((i for i in items if i[_KEYS[name]] == chosen), None)
    return _cut(name, items) if item is None else "streams" in item and item["streams"] is None


def _candidates(db, found, client_id, user, site_url):
    """{поле сайта: подходящие значения, лучшее первым}. Непрочитанный список пуст, причину называет `_gap`."""
    domain, others = host_of(site_url), match.other_projects(db, user, client_id)
    out = {}
    for name, items in found.lists.items():
        if items is None:
            out[name] = []
        elif name == "metrika_counter_id":
            out[name] = [c["id"] for c in items
                         if host_of(c.get("site")) == domain and not match.counter_holder(db, others, c)]
        elif name == "webmaster_host_id":
            # http, https и www одного имени: сначала тот вид адреса, что у сайта
            fits = [h["host_id"] for h in items if h.get("verified") and match.webmaster_fits(h, site_url)]
            out[name] = sorted(fits, key=lambda h: (wm.origin_of(h) != site_url, not h.startswith("https:")))
        elif name == "gsc_site_url":
            fits = [s["site_url"] for s in items if s.get("verified") and gsc_exact(s["site_url"], site_url)]
            out[name] = sorted(fits, key=lambda s: gsc_order(s, site_url))
        else:
            out[name] = [p["property_id"] for p in items
                         if exclusive_ga4(p, domain) and not match.ga4_holder(db, others, p)]
    return out


def _choice(name, values, found, installed):
    """Что выбрать без вопроса. Вебмастер и Search Console: все варианты про один домен, берется первый, но часть сайта
    вместо всего сайта не берется. Счетчик и GA4: единственный, а если на сайте уже работает код (installed), то только
    тот, что на сайте; иначе решает сотрудник."""
    items = found.lists[name]
    if name == "gsc_site_url":
        return values[0] if values and not gsc_part(values[0]) else None
    if name == "ga4_property_id" and not found.site_known:
        return None  # какой код сейчас на сайте, неизвестно: наш ли ресурс, сказать нельзя
    if name == "webmaster_host_id":
        return values[0] if values else None
    if name == "metrika_counter_id" and installed:
        values = [v for v in values if str(v) in installed]
    elif name == "ga4_property_id" and installed:
        values = [p["property_id"] for p in items or () if p["property_id"] in values
                  and any(s.get("measurement_id") in installed for s in p["streams"])]
    elif _gap(name, items):
        return None  # список обрезан или часть ресурсов не прочитана: единственный ли он, неизвестно
    return values[0] if len(values) == 1 else None


def _declined(db, client_id, name):
    """От этого ресурса человек отказался сам: пока только GA4 (он по желанию, решение 802)."""
    return name == "ga4_property_id" and match.ga4_declined(db, client_id)


def _proven(db, found, site, values, chosen=True):
    """Аккаунт имеет отношение к самому сайту. Адрес счетчика и потока GA4 владелец аккаунта пишет сам, поэтому они
    ничего не доказывают. Доказывают права на сайт (Вебмастер, Search Console), ресурс, код которого стоит на сайте,
    и счетчик или ресурс GA4, который уже выбран в проекте. Выбранные сайт Вебмастера и свойство Search Console без
    прав не доказательство: их номер составлен из адреса и одинаков у всех, кто добавил сайт к себе.
    chosen=False: без уже выбранного, оно могло попасть в проект из этого же непроверенного аккаунта."""
    if values.get("webmaster_host_id") or values.get("gsc_site_url"):
        return True
    if chosen and any(getattr(site, name) in {i[_KEYS[name]] for i in found.lists.get(name) or ()}
                      for name in ("metrika_counter_id", "ga4_property_id")):
        return True
    counters = match.probe_counter_ids(db, site.client_id, site.url, running=True)
    if any(str(v) in counters for v in values.get("metrika_counter_id", ())):
        return True
    streams = match.probe_ga4_ids(db, site.client_id, site.url, running=True)
    return any(s.get("measurement_id") in streams for p in found.lists.get("ga4_property_id") or ()
               if p["property_id"] in values["ga4_property_id"] for s in p["streams"])


def save(db, provider, found, client_id, user, existing, site, create_allowed, doubt=False):
    """Сверить с сайтом и сохранить в текущей транзакции. existing: строка подключения или None. Блокировки (человек,
    клиент, подключение, сайт) и commit за маршрутом.

    Возвращает (состояние, причина). "missing": для этого сайта в аккаунте ничего нет и создавать не разрешили, доступ
    не храним. Аккаунт без доказанной связи с сайтом (`_proven`) подключается, только пока терять нечего: нет ни
    прежнего выбора, ни прежнего аккаунта (иначе "saved"). Сотрудник видит причину "unproven": отличить клиента от
    постороннего в таком аккаунте нечем.
    Живое подключение другого аккаунта ссылка не заменяет. Личность в Google не запрашиваем, поэтому свой аккаунт от
    чужого там не отличить и живое подключение Google не заменяется, кроме дозапроса права (`_tops_up`). Отключенное
    или потерянное заменяет аккаунт с доказанной связью, прежний выбор, которого он не видит, снимается: так
    возвращают доступ после подрядчика. doubt: прежний доступ по ссылке был "unproven". Уже выбранный ресурс узнает
    прежний аккаунт, но сомнение снимает только новое доказательство."""
    values, before = _candidates(db, found, client_id, user, site.url), site.metrika_counter_id
    gaps = {name: _gap(name, items) for name, items in found.lists.items()}
    same = (existing is not None and existing.status != "revoked" and bool(existing.provider_uid)
            and hmac.compare_digest(existing.provider_uid.encode(), found.uid.encode()))
    alive = existing is not None and existing.status == "active"
    empty, proven = not any(values.values()), _proven(db, found, site, values)
    asked = provider == "google" and create_allowed  # Google показывает права отдельными отметками: одну могли снять
    create_allowed = create_allowed and (not asked or g.can_add(found.tokens.scope))
    if alive and provider == "google" and google_gap(existing):
        _tops_up(existing, found, site, proven)
    elif alive and not same and (provider == "google" or existing.provider_uid):
        raise AccessError("other_account")
    if empty and not proven:
        if gap := next(filter(None, gaps.values()), None):
            raise AccessError(gap)
        if provider == "google" and g.GSC_SCOPE in set(g.requested_scopes() or ()) - g.granted_set(found.tokens.scope):
            raise AccessError("scopes")  # Search Console не показали: что сайта там нет, сказать нельзя
        if asked and not create_allowed:
            raise AccessError("scopes")  # добавить сайт разрешили на нашей странице, а в Google отметку сняли
        if not create_allowed:
            return "missing", None
    if not proven and (empty or not same):
        # Google, который дали по ссылке ради добавления сайта: терять нечего (ничего не выбрано), а аккаунт сотрудник
        # подтвердит заново, прежнее подтверждение к новому доступу не переходит (google_site)
        again = asked and create_allowed and existing is not None and existing.delegated_domain == host_of(site.url)
        lost = existing is not None and existing.status == "needs_action" and not same and not again
        if lost or any(getattr(site, name) is not None for name in values):
            if gap := next(filter(None, gaps.values()), None):
                raise AccessError(gap)  # доказательство могло остаться в непрочитанном списке
            return "missing", "saved"
    for name, fits in values.items():
        chosen = getattr(site, name)
        if chosen is None or chosen in fits or _keeps(name, found.lists[name], chosen):
            continue
        if alive:
            if provider != "google" or name == "gsc_site_url" and gsc_exact(chosen, site.url):
                raise AccessError("other_account")  # выбор верный, а прав на него у этого аккаунта нет
            # дозапрос: прежний выбор в аккаунте виден (`_tops_up`), меняем лишь негодный сайт Search Console на верный
            if name != "gsc_site_url":
                continue
            if _choice(name, fits, found, ()) is None:
                if any(i["site_url"] == chosen and i.get("verified") for i in found.lists[name]):
                    continue
                raise AccessError("other_account")
        setattr(site, name, None)
    conn = connections.save_tokens(db, client_id, user.id, found.uid, found.tokens, provider=provider, commit=False,
                                   delegated_domain=host_of(site.url),
                                   write_consent_at=now() if create_allowed else None)
    if conn.status != "active":
        raise AccessError("scopes")
    db.refresh(site)  # save_tokens при смене аккаунта Яндекса сбрасывает сайт Вебмастера запросом
    probed = match.probe_counter_ids if provider == "yandex" else match.probe_ga4_ids
    installed = probed(db, client_id, site.url, running=True)
    for name, fits in values.items():
        if fits and getattr(site, name) is None and not _declined(db, client_id, name):
            value = _choice(name, fits, found, installed)
            if value is None:
                continue
            if name == "metrika_counter_id":
                lead_goals.reset_on_counter_change(site, value)
            elif name == "webmaster_host_id":
                wm.reset(site)
            setattr(site, name, value)
    site.updated_at = now()
    if site.metrika_counter_id != before:
        _new_counter(db, client_id)
    db.flush()
    if doubt and proven:
        proven = _proven(db, found, site, values, chosen=False)
    return "connected", None if proven else "unproven"


def _checked(view, url):
    """Проба удалась, свежая и про этот сайт."""
    return (view is not None and view.get("status") == "ok" and view.get("freshness") == "fresh"
            and host_of(view.get("url")) == host_of(url))


def look_at_site(db, client_id, found, prober):
    """found с ответом, известен ли код GA4 на сайте: он решает, какой ресурс наш. Доступ могли дать раньше первой
    проверки сайта, а прошлая могла не удаться или устареть: тогда смотрим сайт сейчас, до выбора. Проверка уже идет:
    ждем ее. Раньше код был, а сейчас сайт не ответил: какой он теперь, неизвестно. GA4 выбирать незачем: сайт не
    трогаем."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    view = site_check.last(db, client_id)
    url = site.url if site is not None and site.ga4_property_id is None and found.lists.get("ga4_property_id") else None
    db.rollback()
    if url is None or _checked(view, url):
        return found
    for _ in range(PROBE_WAIT):
        kind = site_check.refresh(db, client_id, host_of(url), url, prober)
        after = site_check.last(db, client_id)
        db.rollback()
        # рано повторять, но недавняя проба могла быть прежнего адреса сайта: тогда ждем своей очереди
        settled = after is not None and host_of(after.get("url")) == host_of(url)
        if kind not in ("busy", "limited") or (
                kind == "limited" and settled and not site_check.running(db, host_of(url))):
            known = not match.view_ga4_ids(view, url) or _checked(after, url)
            return replace(found, site_known=known)
        time.sleep(1)
    return replace(found, site_known=False)


def choose_google(db, client_id, user_id, tokens, api, used, prober):
    """После обычного подключения Google взять то, что подходит сайту однозначно (`_choice`), чтобы человек не выбирал.
    Заполняет только пустое: прежний выбор не трогает. Сначала сеть без строк базы, затем запись под блокировками
    (человек, клиент, подключение, сайт). used: шифртекст токена этого подключения; за время ответа подключение
    заменили, отключили, передали проект или сменили адрес сайта: ничего не выбираем."""
    url = db.scalar(select(Site.url).where(Site.client_id == client_id, or_(
        Site.gsc_site_url.is_(None), Site.ga4_property_id.is_(None))))
    db.rollback()
    if url is None:
        return
    found = look_at_site(db, client_id, Found(tokens, "", _google_lists(tokens, api)), prober)
    if not auth_service.lock_owner(db, user_id, client_id):
        db.rollback()
        return
    user = db.get(AppUser, user_id)
    conn = connections.get(db, client_id, lock=True, provider="google")
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    if conn is None or conn.status != "active" or conn.access_token_enc != used or site is None or site.url != url:
        db.rollback()
        return
    installed = match.probe_ga4_ids(db, client_id, url, running=True)
    for name, fits in _candidates(db, found, client_id, user, url).items():
        if getattr(site, name) is not None or _declined(db, client_id, name):
            continue
        if (value := _choice(name, fits, found, installed)) is not None:
            setattr(site, name, value)
            site.updated_at = now()
    db.commit()


def unproven(db, conn, site):
    """Доступ к Яндексу дан по ссылке, а связь аккаунта с сайтом не доказана. До добавления сайта в Вебмастер сотрудник
    должен убедиться, что это аккаунт клиента: после подтверждения владелец аккаунта получит права на сайт."""
    if conn is None or conn.status != "active" or not conn.delegated_domain or site is None or site.webmaster_host_id:
        return False
    return str(site.metrika_counter_id) not in match.probe_counter_ids(
        db, site.client_id, site.url, running=True)


def google_gap(conn):
    """Чего не хватает живому доступу Google, который клиент дал по ссылке: ["gsc", "ga4"]. Google показывает права
    отдельными отметками, и человек легко пропускает одну. Пусто: выдано все, что просим, доступ дал не клиент или новое
    согласие отняло бы уже выданное."""
    if conn is None or conn.status != "active" or not conn.delegated_domain:
        return []
    asked, granted = set(g.requested_scopes() or ()), g.granted_set(conn.scopes)
    if not g.configured() or not granted & set(g.SCOPES) <= asked:
        return []
    return [name for name, scope in (("gsc", g.GSC_SCOPE), ("ga4", g.GA4_SCOPE)) if scope in asked - granted]


def google_notes(conn, site, view):
    """Что в подключенном Google осталось без выбора или выбрано не то: {"gsc": код или None, "ga4": [коды G-...]}.
    Считается по нынешнему состоянию, поэтому после исправления пропадает само.
    gsc: "none" сайт не выбран, "part" выбран только раздел сайта, "other" выбран ресурс другого адреса.
    view: последняя проба сайта. ga4: на сайте работает код GA4, а его ресурс не выбран.
    Без кода на сайте GA4 не нужен, и мы о нем молчим."""
    out = {"gsc": None, "ga4": []}
    if conn is None or conn.status != "active" or site is None:
        return out
    granted, chosen = g.granted_set(conn.scopes), site.gsc_site_url
    if g.GSC_SCOPE in granted:
        out["gsc"] = ("none" if chosen is None else "other" if not gsc_matches(chosen, site.url)
                      else "part" if gsc_part(chosen) else None)
    if g.GA4_SCOPE in granted and site.ga4_property_id is None:
        out["ga4"] = sorted(match.view_ga4_ids(view, site.url))
    return out


def _tops_up(existing, found, site, proven):
    """Дозапрос недостающего права. Личность в Google не запрашиваем, поэтому живой доступ заменяет только согласие, где
    прав больше прежнего, видно все уже выбранное и есть связь с сайтом. Иначе AccessError, прежний доступ остается."""
    before, after = g.granted_set(existing.scopes) & set(g.SCOPES), g.granted_set(found.tokens.scope)
    if any(found.lists[name] is None for name in found.lists):
        raise AccessError("unavailable")
    if not before < after & set(g.SCOPES):
        raise AccessError("scopes")
    if not proven or any(getattr(site, name) not in (None, *(i[_KEYS[name]] for i in items))
                         for name, items in found.lists.items()):
        raise AccessError("other_account")


def _new_counter(db, client_id):
    """Настройка сайта (решение 1247): «код найден» и «данные идут» относились к прежнему счетчику."""
    from echo_api import site_setup  # site_setup -> access_providers: импорт на месте, без цикла

    site_setup.nudge(db, client_id, counter_changed=True)


def forget(db, site, existing):
    """Прежний доступ к Яндексу потерян насовсем: отключить его и снять выбор, иначе новый аккаунт клиента
    не подключить (`save`). Это явное действие сотрудника. False: Яндекс работает, снимать нечего."""
    if existing is not None and existing.status == "active":
        return False
    connections.revoke(db, site.client_id, commit=False)
    lead_goals.reset_on_counter_change(site, None)
    wm.reset(site)
    site.metrika_counter_id = site.webmaster_host_id = None
    site.updated_at = now()
    _new_counter(db, site.client_id)
    return True


def check_write(conn):
    """Запись в аккаунт клиента. Обычное подключение: согласие это кнопка владельца. По ссылке: только если человек,
    который дал доступ, разрешил создавать недостающее."""
    return not conn.delegated_domain or conn.write_consent_at is not None


def restrict_discovery(conn, site_url, **parts):
    """Аккаунт клиента может обслуживать и другие компании: при доступе по ссылке их ресурсы сотруднику не видны."""
    domain = conn.delegated_domain
    if not domain:
        return
    for kind, part in parts.items():
        visible = []
        for item in part["items"]:
            if domain != host_of(site_url) or item.get("fits") is not True:
                continue
            if kind == "metrika" and host_of(item.get("site")) != domain:
                continue
            if kind == "gsc" and not gsc_exact(item["site_url"], site_url):
                continue
            if kind == "ga4" and not exclusive_ga4(item, domain):
                continue
            if "in_other_project" in item:
                item["in_other_project"] = None
            visible.append(item)
        gap = _gap(_FIELDS[kind], part["items"])
        part["items"] = visible
        if not visible and part["status"] == "ok":
            # список обрезан или часть ресурсов не прочитана: «ресурсов нет» было бы неправдой
            part.update({"status": "error", "error": gap} if gap else {"status": "none"})
