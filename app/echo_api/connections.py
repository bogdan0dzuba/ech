"""Подключения клиента к Яндексу и Google: сохранение, чтение и отзыв токенов. Все запросы с client_id из сессии.

Одна строка connection на пару (клиент, сервис): provider = "yandex" (Метрика и Вебмастер) или "google" (Search
Console и GA4, Issue #332). Токены шифруются с привязкой к сервису (crypto: client_id|provider|поле), поэтому токен
одного сервиса нельзя подставить в строку другого."""
import hashlib
import time
from datetime import UTC, datetime

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from echo_api import crypto, owner_guard, page_watch_gate, shown_version
from echo_api import google_oauth as g
from echo_api import yandex_oauth as y
from echo_api.models import (
    ArticleDay,
    ArticleReadingWeek,
    ArticleResult,
    ArticleWindow,
    Connection,
    Membership,
    MonthlyReportPart,
    SearchSplit,
    Site,
    SiteMetric,
    SiteMetricHistory,
    WeeklyReportPart,
    WeeklySignal,
    now,
)

PROVIDER = "yandex"
GOOGLE = "google"
PROVIDERS = (PROVIDER, GOOGLE)


def complete(provider: str, scope: str | None) -> bool:
    """Выданы ли права, нужные для работы. Яндекс: базовые (y.BASE_SCOPES; webmaster:verify просится, но без него
    подключение рабочее, данные Вебмастера добирает кнопка статистики). Google: хотя бы одно право на данные (клиент мог
    подключить только Search Console или только Analytics). scope None: сервис не прислал список, права полные."""
    if scope is None:
        return True
    if provider == GOOGLE:
        return g.complete(scope)
    return set(y.BASE_SCOPES) <= set(scope.split())  # webmaster:verify желателен, но без него подключение рабочее


def _requested(provider: str):
    # Сервис не прислал список прав (Яндекс при полной выдаче, Google по документации присылает всегда): выдано все,
    # что просило согласие; подключение просит все права чтения сразу, Google вместе с GA4 (решение подключения 19.12)
    return (g.requested_for(True) or ()) if provider == GOOGLE else y.SCOPES


REFRESH_MARGIN = 120  # секунд до конца срока, когда токен обновляем


def get(db: Session, client_id, lock: bool = False, provider: str = PROVIDER) -> Connection | None:
    """lock=True: строка блокируется до конца транзакции и перечитывается из базы (не из устаревшего объекта сессии)."""
    query = select(Connection).where(Connection.client_id == client_id, Connection.provider == provider)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


class Superseded(RuntimeError):
    """Пока человек был в сервисе, доступ отключили или дали заново: эта попытка началась раньше и его не меняет."""


def save_tokens(db: Session, client_id, user_id, provider_uid: str, tokens,
                provider: str = PROVIDER, *, commit: bool = True, started: datetime | None = None,
                delegated_domain: str | None = None, write_consent_at: datetime | None = None) -> Connection:
    """Создать или заменить подключение. Права аналитики не выданы полностью: статус needs_action, токены хранятся.

    Google: provider_uid пустой (личность в Google не запрашиваем, google_oauth.py), выбор сайта и ресурса при смене
    аккаунта не сбрасывается здесь: поиск показывает, есть ли выбранное в списке нового доступа.

    started: когда человек начал подключение в кабинете (y.started_at). Доступ с тех пор отключили или дали заново:
    Superseded, ничего не записано. None: вызывающий сверяет сам (вход, ссылка клиента).

    delegated_domain, write_consent_at: доступ дал клиент по ссылке (access_providers.save), для какого домена и когда
    разрешил писать. Пишутся вместе с токенами: вторая запись этой строки после сайта была бы не в общем порядке."""
    if provider not in PROVIDERS:
        raise ValueError(provider)
    granted = set((tokens.scope or "").split())
    full = complete(provider, tokens.scope)
    conn = get(db, client_id, lock=True, provider=provider)
    last = None if conn is None else conn.attempt_at or conn.revoked_at
    if started is not None and last is not None and started < last:
        db.rollback()
        raise Superseded()
    if conn is None:
        conn = Connection(client_id=client_id, provider=provider)
        db.add(conn)
    conn.created_by = user_id  # кто дал токены сейчас (у ссылки: кто ее отправил), а не кто подключил первым
    replaced = provider == PROVIDER and conn.provider_uid is not None and conn.provider_uid != provider_uid
    if replaced:
        conn.refresh_token_enc = None  # другой Яндекс-аккаунт: прежний refresh-токен чужой
        # и сайт Вебмастера прежнего аккаунта: «подтвержден» относился к нему, в списке нового его может не быть
        db.execute(
            update(Site)
            .where(Site.client_id == client_id)
            .values(webmaster_host_id=None, wm_state=None, wm_method=None, wm_uin=None, wm_fail_reason=None,
                    wm_checked_at=None)
        )
        # и запросы Вебмастера, прочитанные прежним аккаунтом (Issue #679, приемка PR 699, С7)
        from echo_api import webmaster_queries

        webmaster_queries.erase(db, client_id)
    conn.delegated_domain, conn.write_consent_at = delegated_domain, write_consent_at
    conn.provider_uid = provider_uid
    conn.scopes = " ".join(sorted(granted)) if tokens.scope is not None else " ".join(_requested(provider))
    conn.access_token_enc = crypto.encrypt(tokens.access_token, client_id, provider, "access")
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token, client_id, provider, "refresh")
    elif provider == GOOGLE:
        # личность в Google не хранится, смену аккаунта не увидеть: refresh-токен прежнего аккаунта не оставляем рядом
        # с access-токеном нового (приемка PR 339, F2); без refresh-токена доступ кончится через час, клиент
        # подключит заново
        conn.refresh_token_enc = None
    conn.expires_at = _dt(tokens.expires_at)
    # Google без refresh-токена: доступ кончится через час, «подключено» было бы неправдой (ревью, high)
    no_refresh = provider == GOOGLE and conn.refresh_token_enc is None
    conn.status = "active" if full and not no_refresh else "needs_action"
    conn.reason = None if full and not no_refresh else ("scopes_missing" if not full else "no_refresh_token")
    conn.revoked_at = None
    conn.attempt_at = started or now()
    conn.updated_at = conn.refreshed_at = now()
    # новое подключение: прежние итоги проверки и отметка оповещения к нему не относятся (новый сбой должен прийти нам)
    conn.check_failures, conn.checked_at, conn.check_result, conn.alert_kind = 0, None, None, None
    if provider == PROVIDER:
        from echo_api import site_setup  # site_setup -> connections: импорт на месте, без цикла

        # настройка сайта ждала подключения или права, а законченную новый аккаунт открывает снова (Issue #1207)
        site_setup.nudge(db, client_id, account_changed=replaced, access_renewed=True)
    if commit:
        db.commit()
    else:
        db.flush()
    return conn


def _dt(ts):
    return datetime.fromtimestamp(ts, UTC)


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=now().tzinfo)


class TemporaryError(RuntimeError):
    """Яндекс временно недоступен (сеть, 5xx) или отказал нашему приложению (app=True: секрет, модерация):
    статус подключения не меняется, клиента переподключать не просим."""

    def __init__(self, app: bool = False):
        super().__init__("app_rejected" if app else "unavailable")
        self.app = app


def _check_delegated_domain(db, conn):
    """Доступ по ссылке клиент дал для одного домена: после смены домена его токеном не ходим."""
    domain = conn.delegated_domain
    if domain:
        from echo_api.yandex_api import host_of

        if host_of(db.scalar(select(Site.url).where(Site.client_id == conn.client_id))) != domain:
            raise y.OAuthError("Для нового домена требуется новое согласие")


def access_token(db: Session, conn: Connection, gateway) -> str:
    return access(db, conn, gateway)[0]


def access(db: Session, conn: Connection, gateway) -> tuple[str, bytes]:
    """Действующий access-токен и его шифртекст; просроченный обновляется refresh-токеном под блокировкой строки.

    Шифртекст нужен, чтобы при отказе Яндекса пометить мертвым именно этот токен (mark_needs_action(used=...)):
    после rollback объект перечитывается из базы и уже может держать новый токен другого процесса.
    Отказ по существу (invalid_grant) переводит подключение в needs_action и бросает OAuthRejected.
    Временный сбой Яндекса или отказ нашему приложению бросает TemporaryError без смены статуса.
    """
    _check_delegated_domain(db, conn)
    blob = conn.access_token_enc
    if conn.status == "revoked" or blob is None:
        raise y.OAuthError("Подключение отозвано")
    if not _expiring(conn):
        return crypto.decrypt(blob, conn.client_id, conn.provider, "access"), blob
    return refresh(db, conn, gateway, lambda c: _expiring(c))


def refresh(db: Session, conn: Connection, gateway, needed, mark_rejected: bool = True) -> tuple[str, bytes]:
    """Обновить токены, если needed(строка) истинно для строки, перечитанной под блокировкой.
    Вернуть (токен, шифртекст).

    Блокировка: параллельный вызов не использует уже обновленный (ротированный) refresh-токен второй раз, а условие
    проверяется по свежей строке: если другой процесс уже обновил токен, второй берет его, а не тратит refresh.
    mark_rejected=False: отказ в обновлении только бросает OAuthRejected, статус решает вызывающий (плановое
    обновление еще рабочего токена: прошлый ответ Яндекса мог потеряться, а access-токен жив).
    """
    cid, provider = conn.client_id, conn.provider
    db.refresh(conn, with_for_update=True)
    _check_delegated_domain(db, conn)
    if conn.status == "revoked" or conn.access_token_enc is None:
        db.rollback()
        raise y.OAuthError("Подключение отозвано")
    try:
        current = conn.access_token_enc
        if not needed(conn):
            token = crypto.decrypt(current, cid, provider, "access")
            db.rollback()
            return token, current
        if conn.refresh_token_enc is None:
            if mark_rejected:
                mark_needs_action(db, conn, "no_refresh_token", used=current)
            else:
                db.rollback()
            raise y.OAuthRejected("Нет refresh-токена")
        old_refresh = crypto.decrypt(conn.refresh_token_enc, cid, provider, "refresh")
    except crypto.CryptoError:
        db.rollback()
        raise
    try:
        tokens = gateway.refresh(old_refresh)
    except y.OAuthRejected as e:
        if not mark_rejected:
            db.rollback()
        elif isinstance(e, y.ScopesMissing):
            mark_needs_action(db, conn, "scopes_missing", used=current)
        else:
            mark_needs_action(db, conn, "refresh_rejected", used=current)
        raise
    except y.AppRejected:
        db.rollback()
        raise TemporaryError(app=True) from None
    except y.OAuthError:
        db.rollback()
        raise TemporaryError from None
    blob = crypto.encrypt(tokens.access_token, cid, provider, "access")
    conn.access_token_enc = blob
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token, cid, provider, "refresh")
    conn.expires_at = _dt(tokens.expires_at)
    conn.updated_at = conn.refreshed_at = now()
    if tokens.scope is not None and not complete(provider, tokens.scope) and conn.status == "active":
        # права урезаны: новые токены сохраняем (старый refresh-токен мог стать недействительным), клиента просим
        # подключиться заново; строка под блокировкой и перечитана, поэтому запись по объекту здесь безопасна
        conn.status, conn.reason = "needs_action", "scopes_missing"
        conn.scopes = " ".join(sorted(set(tokens.scope.split())))
    elif tokens.scope is not None and provider == GOOGLE:
        # Google: рабочее подключение может потерять одно из двух прав (клиент снял его в аккаунте Google)
        conn.scopes = " ".join(sorted(set(tokens.scope.split())))
    owner_guard.commit_anyway(db)  # прежний ключ сервис мог уже погасить: новый нужен проекту и при новом владельце
    return tokens.access_token, blob


def _expiring(conn: Connection, margin: float = REFRESH_MARGIN) -> bool:
    return conn.expires_at is None or _aware(conn.expires_at).timestamp() - time.time() <= margin


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены ключа (старый в TOKEN_ENC_KEY_PREV): перешифровать токены новым ключом.

    Возвращает (перешифровано полей, нечитаемых полей). Нечитаемые пропускаются и не мешают остальным:
    пока они есть, TOKEN_ENC_KEY_PREV убирать нельзя.
    """
    rows = select(Connection).where(Connection.access_token_enc.is_not(None))
    return crypto.rewrap_rows(db, rows, lambda conn: [("access_token_enc", conn.client_id, conn.provider, "access"),
                                                      ("refresh_token_enc", conn.client_id, conn.provider, "refresh")])


REASONS = ("scopes_missing", "refresh_rejected", "no_refresh_token", "api_rejected")


def mark_needs_action(db: Session, conn: Connection, reason: str = "api_rejected", *, used: bytes):
    """Условный UPDATE по состоянию в базе, а не по объекту в памяти. Возвращает True, если статус изменен.

    - только активная строка: отозванное подключение (клиент нажал «Отключить», пока шел запрос к Яндексу) не оживает;
    - только если в строке все еще тот access-токен, который отверг Яндекс (used, шифртекст из access() или refresh(),
      а не из объекта: объект после rollback перечитывается): если за это время клиент подключился заново или другой
      процесс обновил токен, свежий токен не помечается мертвым.
    """
    if reason not in REASONS or not isinstance(used, bytes):
        raise ValueError(reason)
    result = db.execute(
        update(Connection)
        .where(Connection.id == conn.id, Connection.status == "active", Connection.access_token_enc == used)
        .values(status="needs_action", reason=reason, updated_at=now())
    )
    owner_guard.commit_anyway(db)
    db.refresh(conn)
    return result.rowcount == 1


DISCOVER_INTERVAL = 15  # секунд между поисками счетчиков у одного клиента (квоты Яндекса общие для приложения)


def allow_discover(db: Session, client_id, provider: str = PROVIDER) -> bool:
    """Один поиск в 15 секунд на клиента и сервис, счетчик в базе (работает при нескольких процессах)."""
    result = db.execute(
        update(Connection)
        .where(
            Connection.client_id == client_id,
            Connection.provider == provider,
            (Connection.last_discover_at.is_(None))
            | (Connection.last_discover_at < func.now() - text("interval '%d seconds'" % DISCOVER_INTERVAL)),
        )
        .values(last_discover_at=func.now())
    )
    db.commit()
    return result.rowcount == 1


# site_health.GOOGLE_KEYS (импорт оттуда был бы циклом)
GOOGLE_METRIC_SOURCES = ("google_search", "google_genai", "google_traffic")


REPORT_LOCK_NS = 719_001  # блокировка сборки недельного и месячного отчетов клиента (weekly_report, monthly_report)


def report_lock_key(client_id) -> int:
    return int.from_bytes(hashlib.sha256(str(client_id).encode()).digest()[:4], "big", signed=True)


def erase_google_data(db: Session, client_id) -> None:
    """Стереть данные Google проекта, не фиксируя транзакцию: строки site_metric источников Google (числа и отметки
    проверки no_rows) и их история по дням (site_metric_history, Issue #602), снимки вклада статей Google
    (article_window, Issue #604) и вклад статей по дням (article_day, остаток Issue 865), переходы по названию
    компании (search_split), выбранный сайт Search Console и ресурс GA4 (Issue #502, решение владельца 15.12.2026).
    Только этот client_id; Яндекс (числа, счетчик, Вебмастер) и исходный срез (решение 85: Google в него вручную не
    пишется) не затрагиваются.
    Сначала сайт, как у передачи проекта: подключения Google может не быть, и общей строки у них нет (Issue #1514).
    Затем блокировка сборки недельного отчета этого клиента (ждет, пока идущая сборка допишет части): сборка читает
    Google в своем снимке и без этого вставила бы части Google уже после стирания (решение 110, приемка PR 744, С1)."""
    db.execute(select(Site.id).where(Site.client_id == client_id).with_for_update(key_share=True))
    db.execute(select(func.pg_advisory_xact_lock(REPORT_LOCK_NS, report_lock_key(client_id))))
    db.execute(
        delete(SiteMetric).where(SiteMetric.client_id == client_id, SiteMetric.source.in_(GOOGLE_METRIC_SOURCES))
    )
    # история чисел Google по дням (Issue #602): те же данные Google клиента, стираются вместе с нынешними
    db.execute(delete(SiteMetricHistory).where(SiteMetricHistory.client_id == client_id,
                                               SiteMetricHistory.source.in_(GOOGLE_METRIC_SOURCES)))
    # числа Google по вышедшим статьям (Issue #453): тоже данные Google клиента, строки Яндекса (индексация) остаются
    db.execute(delete(ArticleResult).where(ArticleResult.client_id == client_id,
                                           ArticleResult.source == "google_search"))
    # части недельного отчета, прочитавшие данные Google (Issue #719, решение 110): одно условие по флагу; части Яндекса
    # и общие остаются
    db.execute(delete(WeeklyReportPart).where(WeeklyReportPart.client_id == client_id, WeeklyReportPart.google))
    # части месячного отчета на данных Google (Issue #1315): тот же флаг
    db.execute(delete(MonthlyReportPart).where(MonthlyReportPart.client_id == client_id, MonthlyReportPart.google))
    # находки сигналов на данных Google (Issue #720): тоже одно условие по флагу
    db.execute(delete(WeeklySignal).where(WeeklySignal.client_id == client_id, WeeklySignal.google))
    # вклад статей по числам Google (Issue #604) и статьи в ответах ИИ (Issue #2036): снимки Search Console, строки
    # статей уходят каскадом
    db.execute(delete(ArticleWindow).where(ArticleWindow.client_id == client_id,
                                           ArticleWindow.source.in_(("google_search", "google_genai"))))
    db.execute(delete(ArticleDay).where(ArticleDay.client_id == client_id, ArticleDay.source == "google_search"))
    # переходы по названию компании и без него (Issue #2055)
    db.execute(delete(SearchSplit).where(SearchSplit.client_id == client_id, SearchSplit.system == GOOGLE))
    db.execute(update(Site).where(Site.client_id == client_id).values(gsc_site_url=None, ga4_property_id=None))
    from echo_api import strategy_service  # strategy_service -> connections: импорт на месте, без цикла

    strategy_service.erase_google(db, client_id)
    # проверка страниц (решение 1344): состояния и показы Google стираются, согласие снимается; запрет новых статей
    # (hold_new) остается, иначе отключение Google молча открыло бы выпуск. После Site: тот же порядок блокировок,
    # что у смены адреса сайта
    page_watch_gate.forget(db, client_id, enabled=False)
    from echo_api import google_site  # google_site -> connections: импорт на месте, без цикла

    google_site.forget(db, client_id)  # незаконченное добавление сайта шло с этим доступом (Issue #357)


def google_shared(db: Session, client_id, *, any_site: bool = False) -> bool:
    """Может ли разрешение аккаунта Google быть нужно другому проекту. Отзыв любого токена снимает у аккаунта все
    разрешение нашему приложению, и другие сайты этого аккаунта отключились бы. Вызывать до стирания (revoke).

    Чей аккаунт, мы не знаем (личность в Google не запрашиваем), поэтому судим по признакам. Лишнее совпадение не
    страшно: у нас доступ стирается в любом случае, а разрешение человек может убрать сам.
    1. Google другого проекта подключал тот же человек (или отправил ссылку: он мог открыть ее сам), или владелец
       проектов один.
    2. Сайт тот же или его поддомен (дубль проекта под другим входом). Адрес сайта человек пишет сам, и по ответу он
       узнал бы, что чужой сайт у нас есть. Поэтому считаем, только если Google уже отдавал этому проекту данные всего
       сайта, а не его раздела (на общем хосте разделы у разных людей): тогда права на сайт есть. any_site=True: без
       этого условия и с родительским доменом, когда ответ видим только мы (удаление проекта)."""
    owners = select(Membership.user_id).where(Membership.client_id == client_id, Membership.role == "owner")
    people = {*db.scalars(owners), *db.scalars(select(Connection.created_by).where(
        Connection.client_id == client_id, Connection.provider == GOOGLE, Connection.status != "revoked"))} - {None}
    others = (Connection.client_id != client_id, Connection.provider == GOOGLE, Connection.status != "revoked")
    owned = select(Membership.client_id).where(Membership.user_id.in_(people), Membership.role == "owner")
    if db.scalar(select(Connection.id).where(*others, or_(
            Connection.created_by.in_(people), Connection.client_id.in_(owned))).limit(1)) is not None:
        return True
    from echo_api.google_api import gsc_part
    from echo_api.site_health import norm_subject  # site_health -> connections: импорт на месте, без цикла
    from echo_api.yandex_api import host_of

    site = db.execute(select(Site.url, Site.gsc_site_url).where(Site.client_id == client_id)).first()
    if site is None or not (mine := host_of(site.url)):
        return False
    # числа этого сайта (их период) или отметка «Google ответил, строк нет»; сбой сбора прежний период не стирает
    if not any_site:
        chosen = site.gsc_site_url
        if not chosen or gsc_part(chosen) or db.scalar(select(SiteMetric.source).where(
                SiteMetric.client_id == client_id, SiteMetric.source == "google_search",
                SiteMetric.subject == norm_subject(chosen),
                or_(SiteMetric.period_from.is_not(None), SiteMetric.error == "no_rows"))) is None:
            return False
    urls = db.scalars(select(Site.url).join(Connection, Connection.client_id == Site.client_id).where(*others))
    hosts = [host_of(url) for url in urls]
    return any(h == mine or h.endswith("." + mine) or (any_site and h and mine.endswith("." + h)) for h in hosts)


def revoke(db: Session, client_id, provider: str = PROVIDER, *, commit: bool = True,
           expected: str | None = None) -> bool:
    """Стереть токены у нас. У Яндекса клиент отзывает доступ в настройках Яндекс ID (инструкция в кабинете);
    у Google доступ дополнительно отзывает маршрут отключения (google_routes.py) по прочитанному до стирания токену.

    Один UPDATE по строке в базе, а не запись устаревшего объекта: если строку держит обновление токена, отзыв ждет
    блокировку и стирает уже новые токены (поле, совпавшее со старым значением в памяти, не пропускается).

    Google (Issue #502): в той же транзакции стираются данные Google проекта (erase_google_data), даже если
    подключения уже нет или оно отозвано (остаток данных, повторное отключение). Сначала UPDATE строки подключения:
    он берет ее блокировку, а сборщик чисел Google пишет под той же блокировкой (google_metrics.guard) и после
    отзыва не пишет, поэтому числа, полученные до отключения, не появятся после него.

    Яндекс (Issue #679): стираются популярные запросы Вебмастера (wm_query) и их следы в версиях стратегии
    (webmaster_queries.erase) и недели чтения статей (article_reading_week, Issue #858); числа «Здоровья сайта»
    остаются, как раньше (итоги по сайту без запросов), и переходы с наших постов тоже (social_post_stat, #1131).

    expected: версия подключения, которую видел человек (shown_version). Оно уже другое: Changed, ничего не стерто."""
    if expected is not None:
        shown_version.check(db, get(db, client_id, lock=True, provider=provider), expected)
    result = db.execute(
        update(Connection)
        .where(Connection.client_id == client_id, Connection.provider == provider, Connection.status != "revoked")
        .values(
            access_token_enc=None, refresh_token_enc=None, expires_at=None, status="revoked", reason=None,
            delegated_domain=None, write_consent_at=None, revoked_at=now(), attempt_at=now(), updated_at=now(),
            alert_kind=None, check_failures=0,
        )
    )
    if provider == GOOGLE:
        erase_google_data(db, client_id)
    else:
        # популярные запросы Вебмастера (Issue #679) стираются при отключении Яндекса; сборщик пишет снимок под
        # блокировкой строки подключения (webmaster_queries.record), поэтому после отзыва снимок не появится
        from echo_api import webmaster_queries  # site_health -> connections: импорт на месте, без цикла

        webmaster_queries.erase(db, client_id)
        # чтение статей из контентной аналитики Метрики (Issue #858): недели и строки статей (каскадом) стираются при
        # отключении Яндекса; сборщик пишет под блокировкой строки подключения (article_reading._still_same)
        db.execute(delete(ArticleReadingWeek).where(ArticleReadingWeek.client_id == client_id))
        from echo_api import site_setup  # site_setup -> connections: импорт на месте, без цикла

        site_setup.forget_login(site_setup.setup_of(db, client_id, lock=True))
    if commit:
        db.commit()
    return result.rowcount == 1


# имена статусов кабинета (web/src/api/types.ts)
STATUS_VIEW = {"active": "connected", "needs_action": "action_required", "revoked": "revoked"}


def summary(*conns: Connection | None):
    """Подключения для /api/me: Яндекс первым (кабинет ищет его по provider), отсутствующие пропускаются."""
    return [
        {
            "provider": conn.provider,
            "status": STATUS_VIEW[conn.status],
            "version": shown_version.of(conn),  # возвращается при отключении
            "scopes": conn.scopes.split(),
            "updated_at": _aware(conn.updated_at).isoformat(),
            "reason": conn.reason if conn.status == "needs_action" else None,  # null = нет данных или не нужно
            "checked_at": _aware(conn.checked_at).isoformat() if conn.checked_at else None,
            # доступ дал клиент по ссылке: заново его дает тоже он, а не сотрудник своим аккаунтом
            "delegated": conn.delegated_domain is not None and conn.status != "revoked",
        }
        for conn in conns
        if conn is not None
    ]
