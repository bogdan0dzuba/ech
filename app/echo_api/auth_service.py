"""Вход, регистрация и серверные сессии. Токен сессии в базе только в виде sha256."""
import hashlib
import logging
import secrets
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import and_, delete, func, not_, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from echo_api import access, alerts, client_seat, mfa
from echo_api import yandex_oauth as y
from echo_api.config import OFFER_CONSENT_VERSION, Settings
from echo_api.database import Base, session_factory
from echo_api.db_locks import person_first
from echo_api.finance.finance_db import client_has_finance_records
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditLog,
    Client,
    Connection,
    Consent,
    EmailChallenge,
    Membership,
    OAuthNonce,
    PlatformAuditLog,
    SupportSession,
    UserSession,
    now,
)
from echo_api.name_chars import has_format_char
from echo_api.session_cookie import TOKEN_BYTES
from echo_api.source_limit import KNOWN_MAX
from echo_api.source_limit import sessions as known_sessions

TOUCH_EVERY = timedelta(hours=1)
ABSOLUTE_SESSION_DAYS = 90  # скользящее продление не дольше этого срока от создания сессии
STATE_TTL = y.STATE_TTL


class AuthError(RuntimeError):
    """code идет в адрес ?auth_error=, без секретов и персональных данных."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class NoNonceStore:
    """Для /start: nonce не запоминается (см. DbNonceStore), поэтому базы там нет."""

    def add(self, nonce, expires_at):
        pass


class DbNonceStore:
    """Хранилище использованных nonce для yandex_oauth (контракт add/consume).

    /start в базу не пишет (state подписан и имеет срок), поэтому поток запросов к /start не заполняет таблицу и не
    закрывает вход. Строка появляется только в callback, после проверки подписи, cookie и срока: вставка nonce,
    конфликт ключа значит повтор. Просроченные строки удаляются при каждой вставке.
    """

    def __init__(self, db: Session):
        self.db = db

    def add(self, nonce, expires_at):
        """Ничего не храним: см. описание класса."""

    def consume(self, nonce, now_ts, expires_at=None):
        expires = expires_at if expires_at is not None else now_ts + STATE_TTL
        if now_ts > expires:
            return False
        # запас 10 секунд: часы проверки state (целые секунды) и очистки не должны разойтись, иначе повтор проскочит
        self.db.execute(delete(OAuthNonce).where(OAuthNonce.expires_at < now() - timedelta(seconds=10)))
        try:
            self.db.add(OAuthNonce(nonce=nonce, expires_at=datetime.fromtimestamp(expires, now().tzinfo)))
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return False
        return True


def hash_token(raw: str) -> bytes:
    return hashlib.sha256(raw.encode()).digest()


def email_signup_allowed(db: Session, settings: Settings, email: str) -> bool:
    """Отправлять ли код входа: аккаунт с адресом есть и не отключен, или регистрация допускает адрес (access,
    решение 52: режим, список, приглашение; почта на домене Яндекса считается логином Яндекса).

    Ответ клиенту от этого не зависит (одинаковый для всех адресов), меняется только то, уйдет ли письмо.
    """
    user = db.scalar(select(AppUser).where(AppUser.email == email))
    if user is not None:
        return user.disabled_at is None and user.platform_role != "super_admin"
    return access.signup_allowed(db, settings, {access.identity_lenient(email)} - {None})


log = logging.getLogger("echo_api.auth")


def _is_owner(settings: Settings, login: str) -> bool:
    return access.is_owner_login(settings, login)


def _ensure_super_admin(db: Session, user: AppUser, source: str):
    """Владелец (логин из ECHO_SUPERADMIN_YANDEX_LOGIN, решение 29, без нее хэш OWNER_YANDEX_LOGIN_SHA256, решение 53)
    получает роль super_admin, если ее ни у кого нет.

    Роль привязывается к человеку (yandex_uid), а не к логину: смена переменной не передает роль другому. Передать
    роль можно только правкой базы на сервере (команды echo-admin пока нет, Issue #65). Выдача пишется в журнал.
    Второй super_admin запрещен и уникальным индексом (миграция 0009).
    """
    if user.platform_role == "super_admin":
        return
    other = db.scalar(select(AppUser.id).where(AppUser.platform_role == "super_admin", AppUser.id != user.id))
    if other is not None:
        log.warning("Роль super_admin уже у другого пользователя: владелец не повышен")
        return
    previous = user.platform_role
    user.platform_role = "super_admin"
    db.flush()
    db.add(PlatformAuditLog(actor_user_id=user.id, actor_role="system", action="role.grant_super_admin",
                            object_id=str(user.id),
                            detail={"reason": "owner_login", "source": source, "previous": previous}))
    log.info("Владелец получил роль super_admin")


def _new_slug(db: Session) -> str:
    while True:
        slug = "c-" + secrets.token_hex(4)
        if db.scalar(select(Client.id).where(Client.slug == slug)) is None:
            return slug


def _record_consents(db: Session, user: AppUser, version: str, offer: bool = False):
    """Согласие на обработку данных при каждом входе; принятие оферты, только если человек поставил свою отметку."""
    rows = [("pd", version)] + ([("offer", OFFER_CONSENT_VERSION)] if offer else [])
    for kind, version in rows:
        exists = db.scalar(
            select(Consent.id).where(
                Consent.user_id == user.id, Consent.kind == kind, Consent.version == version
            )
        )
        if exists is None:
            db.add(Consent(user_id=user.id, kind=kind, version=version))


def _first_project(db: Session, user: AppUser, target: Client | None, name: str) -> None:
    """Новый человек владеет своим проектом. Проект, который ведет сотрудник, свой кабинет не заводит: место в нем
    дает приглашение (client_seat.take в _finish_login)."""
    if target is None and has_format_char(name):
        raise AuthError("bad_name")
    client = target or Client(name=name, slug=_new_slug(db))
    seat = target is not None and client_seat.owned(db, target.id)
    db.add_all([user, client])
    db.flush()
    if not seat:
        db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))


def _need_offer(db: Session, user: AppUser | None, created: bool, offer: bool):
    """Новый клиент без отметки об оферте аккаунт не получает. Кто уже входил, заново ее не принимает, сотруднику она не
    нужна (роль к этому времени уже выдана). Вызывать до фиксации входа."""
    if created and user is not None and user.platform_role == "client" and not offer:
        db.rollback()
        raise AuthError("offer_required")


def email_needs_offer(db: Session, settings: Settings, email: str) -> bool:
    """Первый вход этим адресом откроет аккаунт клиента: спросить оферту, пока верный код еще не погашен."""
    if db.scalar(select(AppUser.id).where(AppUser.email == email)) is not None:
        return False
    keys = {access.identity_lenient(email)} - {None}
    return access.registration_target(db, settings, keys)[0] and not access.active_invites(db, keys)


def _finish_login(db, user, created, target):
    """Исключение для сотрудника действительно, только если роль фактически выдана до фиксации входа."""
    from echo_api.work_access import enforcing

    invited = access.apply_on_login(db, user, created)
    if created and user.platform_role == "client" and (enforcing() or target is not None):
        # Приглашение могло истечь между проверкой и погашением. Незаконченный вход откатываем целиком.
        if target is None or not db.scalar(select(AccessGrant.id).where(
                AccessGrant.kind == "client_invite", AccessGrant.used_by == user.id,
                AccessGrant.invited_client_id == target.id, AccessGrant.used_at.is_not(None))):
            db.rollback()
            raise AuthError("signup_closed")
    return invited


def _met(e) -> bool:
    """Два первых входа встретились: совпал адрес, аккаунт Яндекса или slug (23505) либо база сняла взаимную
    блокировку (40P01). Другое нарушение это наша ошибка, ее видно в журнале как есть."""
    return getattr(e.orig, "sqlstate", None) in ("23505", "40P01")


def _twice(db: Session, enter) -> AppUser:
    """Вход с одной попыткой заново. Второй вход того же человека в ту же секунду ждет первый, а потом видит уже
    использованное приглашение (`signup_closed`) или занятый адрес: повтор находит готовый аккаунт (Issue #916)."""
    try:
        return enter()
    except AuthError as e:
        if e.code != "signup_closed":
            raise
    except (IntegrityError, OperationalError) as e:
        if not _met(e):
            raise
    db.rollback()
    try:
        return enter()
    except (IntegrityError, OperationalError) as e:
        db.rollback()
        if not _met(e):
            raise
        raise AuthError("oauth_failed") from None


def _enter(db: Session, user: AppUser, created: bool, target, settings: Settings, offer: bool) -> AppUser:
    """Приглашения, оферта и согласия вошедшего, затем commit."""
    invited = _finish_login(db, user, created, target)
    _need_offer(db, user, created, offer)
    _record_consents(db, user, settings.consent_version, offer)
    db.commit()
    if invited:  # роль admin выдана по приглашению: владельцу в Telegram, после фиксации (решение 112)
        alerts.send_async(alerts.ADMIN_INVITE_USED_TEXT)
    return user


def sign_in(db: Session, info, settings: Settings, offer: bool = False) -> AppUser:
    """Найти или создать человека по yandex_uid. info: YandexUser. Согласие уже получено на шаге /start."""
    if len(info.login or "") > 128:  # колонка yandex_login; у Яндекса логины до 30 символов, длиннее = сбой ответа
        raise AuthError("oauth_failed")

    def enter() -> AppUser:
        user = db.scalar(select(AppUser).where(AppUser.yandex_uid == info.uid))
        created, target = user is None, None
        if user is None:
            allowed, target = access.registration_target(
                db, settings, {access.identity_lenient(info.login)} - {None}, yandex=True)
            if not allowed:
                raise AuthError("signup_closed")
            user = AppUser(yandex_uid=info.uid, yandex_login=info.login, display_name=info.display_name)
            # владелец платформы получает такой же клиент, как любой человек: Echo AI и Лида это его обычные проекты
            # (решение 99, Issue #440), особого клиента и сайта при входе нет
            _first_project(db, user, target, info.display_name)
        elif user.disabled_at is not None:
            raise AuthError("disabled")
        user.yandex_login, user.display_name, user.last_login_at = info.login, info.display_name, now()
        # адрес из Яндекс ID только для связи (решение 949): не способ входа, по нему ничего не ищется и не связывается
        if getattr(info, "email", None):
            user.yandex_email, user.yandex_email_at = info.email, now()
        if _is_owner(settings, info.login):
            _ensure_super_admin(db, user, settings.owner_login_source)
        return _enter(db, user, created, target, settings, offer)

    return _twice(db, enter)


def _name_from_email(email: str) -> str:
    return email.split("@", 1)[0][:200] or "Клиент"


def sign_in_email(db: Session, email: str, settings: Settings, offer: bool = False) -> AppUser:
    """Вход по подтвержденному кодом адресу (решение 50). Человек ищется только по почте: совпадение с Яндекс-аккаунтом
    не угадывается (адрес из Яндекс ID, если он есть, только для связи, решение 949), объединить аккаунты можно
    привязкой в настройках.

    Роль super_admin по почте не выдается: владелец определяется Яндекс-логином (решение 29).
    В аккаунт super_admin по почте не входят (use_yandex), даже если почта привязана: сессия открывает
    всю «Команду», а код из письма слабее входа в Яндекс ID.
    """
    def enter() -> AppUser:
        user = db.scalar(select(AppUser).where(AppUser.email == email))
        created, target = user is None, None
        if user is None:
            allowed, target = access.registration_target(db, settings, {access.identity_lenient(email)} - {None})
            if not allowed:
                raise AuthError("signup_closed")
            name = _name_from_email(email)
            user = AppUser(email=email, email_verified_at=now(), display_name=name)
            _first_project(db, user, target, name)
        elif user.disabled_at is not None:
            raise AuthError("disabled")
        elif user.platform_role == "super_admin":
            raise AuthError("use_yandex")
        user.last_login_at = now()
        return _enter(db, user, created, target, settings, offer)

    return _twice(db, enter)


class LinkError(RuntimeError):
    """already_linked, merge_needs_support, disabled."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


BLOCK = "block"  # строки про клиента есть: клиента не удаляем, слияние отвечает merge_needs_support
DROP = "drop"  # строки уходят вместе с клиентом (ON DELETE CASCADE), их восстанавливает один шаг человека
OWNER_ONLY = "owner_only"  # членство: клиент должен принадлежать одному владельцу

# Правило слияния для каждой внешней ссылки на client (Issue #370, A-DB-01, решения 50, 70, 79): таблица -> правило.
# Принцип: удалить при слиянии можно только то, что человек восстановит сам; всё остальное, а также всё неясное,
# блокирует слияние (объединяет поддержка вручную, Issue #363). Тест test_merge_rules_cover_every_client_foreign_key
# перечисляет внешние ключи на client из метаданных SQLAlchemy и падает на ссылке без правила (в том числе в схеме
# finance: ее правила в finance_db.MERGE_BLOCKING_TABLES), поэтому новая таблица с client_id не может молча
# оказаться в удаляемом клиенте. ON DELETE SET NULL и RESTRICT допустимы только с правилом BLOCK.
MERGE_RULES = {
    "membership": OWNER_ONLY,
    "site": BLOCK,
    "site_metric": BLOCK,
    "site_speed_run": BLOCK,  # замеры скорости PageSpeed по страницам (Issue #38): как site_metric
    "site_metric_history": BLOCK,  # история чисел по дням (Issue #602): как site_metric, каскад стер бы ее молча
    # визиты и заявки по источнику визита по дням и итог их сбора (Issue #613): как site_metric_history
    "site_traffic_day": BLOCK,
    "site_traffic_state": BLOCK,
    # страницы сайта по данным Метрики за период (решение 872): снимок периода, как разрезы по источнику визита
    "site_page_window": BLOCK,
    "site_page_day": BLOCK,  # те же страницы по дням (Issue #760)
    # части недельного отчета клиенту (Issue #719): снимок недели, пересобрать его по прежним данным нельзя; каскад при
    # слиянии стер бы все молча
    "weekly_report_part": BLOCK,
    "monthly_report_part": BLOCK,  # части месячного отчета (Issue #1315): тот же снимок, только за месяц
    # сигналы недельного отчета (Issue #720): часть того же снимка недели, пересобрать по прежним данным нельзя
    "weekly_signal": BLOCK,
    # снимки вклада статей за период (Issue #604): как site_metric_history, пересобираются сборщиком
    "article_window": BLOCK,
    # недели чтения статей (Issue #858): как article_window, пересобираются сборщиком не дальше 12 закрытых недель
    "article_reading_week": BLOCK,
    # отклик на посты в соцсетях (Issue #1131): снимается один раз в возрасте семи дней, заново его не собрать
    "social_post_stat": BLOCK,
    # вклад статей по дням (остаток Issue 865): как снимки периода, пересобираются сборщиком
    "article_day": BLOCK,
    # контрольные вопросы к нейросетям (Issue #658): панель утверждает админ, замеры стоят денег, текст ответа это
    # доказательство; каскад при слиянии стер бы все молча
    "ai_panel": BLOCK,
    "ai_panel_question": BLOCK,
    "ai_brand_alias": BLOCK,
    "ai_probe_run": BLOCK,
    "ai_probe_answer": BLOCK,
    "ai_probe_spend": BLOCK,
    # визиты роботов нейросетей на блоге (Issue #611): счет по журналу Caddy, восстановить нельзя (журнал не хранится)
    "ai_bot_visit": BLOCK,
    "wm_sync": BLOCK,  # отметка об отправке карты сайта в Вебмастер клиента (решение 117)
    "indexnow_submission": BLOCK,  # журнал уведомлений IndexNow по блогу клиента: привязан к имени блога (решение 128)
    # исходный срез показателей сайта (решение 85): доказательство «до», каскад при слиянии стер бы его
    "site_baseline": BLOCK,
    "site_baseline_item": BLOCK,
    "wp_credential": BLOCK,  # зашифрованные доступы WordPress (решение 76)
    "repo_access": BLOCK,  # зашифрованный токен репозитория сайта и формат статьи (решение 131)
    "repo_blob_approval": BLOCK,  # решения по файлам репозитория статей (решение 895, часть 5а): как repo_access
    "channel_autopost": BLOCK,  # разрешение анонсов в канале (Issue #1131): живет вместе с каналом
    "post_call": BLOCK,  # призыв клиента в постах соцсетей (Issue #1131): как разрешение анонсов
    "call_template": BLOCK,  # сохраненные подписи клиента (Issue #1954)
    "dzen_setup": BLOCK,  # подключение Дзена со слов клиента (Issue #1928)
    "dzen_repo_feed": BLOCK,  # разрешение на ленту Дзена в репозитории сайта (Issue #1938): как repo_access
    "draft_version": BLOCK,  # версии черновиков по просьбам клиента (Issue #1131)
    "draft_picture": BLOCK,  # картинки постов по описаниям клиента (Issue #1131)
    "picture_template": BLOCK,  # сохраненные описания картинок (Issue #1131)
    "picture_prompt": BLOCK,  # промпты картинок публикаций (Issue #1954)
    "vk_channel": BLOCK,  # зашифрованный ключ сообщества ВКонтакте (Issue #1131)
    "threads_channel": BLOCK,  # зашифрованный токен профиля Threads (Issue #1133)
    "tg_channel": BLOCK,  # канал Telegram клиента для анонсов (Issue #109): владение доказано кодом
    # безопасная правка сайта (решение 109): разрешение, правки и журнал; каскад стер бы доказательство
    "site_edit_setting": BLOCK,
    "site_edit": BLOCK,
    "site_edit_event": BLOCK,
    # настройка сайта под ключ (Issue #1207): согласие, журнал и отмена установленного на сайт
    "site_setup": BLOCK,
    "site_setup_op": BLOCK,
    "google_site": BLOCK,  # добавление сайта в Search Console доступом Google этого проекта (Issue #357)
    "client_blog": BLOCK,  # поддомен блога, подтвержденный TXT-записью, и настройки (решение 90)
    "brief": BLOCK,
    "article": BLOCK,
    "article_variant": BLOCK,
    "article_media": BLOCK,
    "publication": BLOCK,
    "article_result": BLOCK,  # числа по вышедшей статье (Issue #453), как публикация
    "article_search_day": BLOCK,  # показы Яндекса по статье за день (Issue #608), как article_result
    "yandex_qa_day": BLOCK,  # дни мониторинга запросов Вебмастера (Issue #608), как site_metric_history
    "yandex_qa_run": BLOCK,  # пересмотр дней Яндексом (Issue #2069), как yandex_qa_day
    "index_gate": BLOCK,  # калитка индексации (Issue #609): включил и задал пороги админ, состояние оповещения
    # проверка страниц (решение 1344): настройка владельца проекта, запрет новых статей, история и решения по страницам
    "page_watch": BLOCK,
    "page_watch_page": BLOCK,
    "page_watch_day": BLOCK,
    "search_problem": DROP,  # соберется заново по снимку Вебмастера и проверке страниц
    "page_check": DROP,  # память своей проверки страниц: соберется за следующий проход
    "page_trial": BLOCK,
    "page_task": BLOCK,
    # правка страниц (Issue #1359): согласие и правки того сайта, чей репозиторий подключен
    "page_edit_setting": BLOCK,
    "page_edit": BLOCK,
    "page_improve": BLOCK,
    "page_lift": BLOCK,
    "page_merge_batch": BLOCK,
    "page_merge_item": BLOCK,
    "notify_chat": BLOCK,  # привязанный чат Telegram (решение 51)
    "notify_message": BLOCK,
    "notify_report_message": BLOCK,  # тексты недельного отчета в Telegram (Issue #722): как сводки
    "sales_event": BLOCK,
    "audit_report": BLOCK,  # привязанный отчет аудита, ON DELETE SET NULL (Issue #360, решение 70)
    "deletion_request": BLOCK,  # любая заявка, даже решенная: ON DELETE SET NULL, запись истории (решение 79)
    # журнал выгрузки облачного брифа: копия вне России, ON DELETE SET NULL, запись переживает клиента (Issue #371)
    "brief_export": BLOCK,
    # журнал действий админа и клиента по клиенту: каскад стер бы его вместе с клиентом (приемка PR 386)
    "audit_log": BLOCK,
    "support_session": BLOCK,  # входы поддержки в кабинет клиента с причиной (решение 31)
    # стратегия (Issue #452): набор тем загрузил админ, версии хранят согласование плана клиентом, отклонения это
    # решения клиента; каскад при слиянии стер бы их молча
    "strategy_topic_set": BLOCK,
    "strategy": BLOCK,
    "strategy_topic_veto": BLOCK,
    "access_invite": BLOCK,  # приглашение нельзя передавать на другой сайт
    "service_activation": BLOCK,  # разрешение привязано к сайту и пакету
    "service_package": BLOCK,  # оплаченный объем и учет услуги (Issue #601): каскад стер бы его молча
    "service_package_event": BLOCK,  # история изменений тарифа (решение 945): каскад стер бы ее молча
    "strategy_topic_review": BLOCK,  # решения Echo AI по темам (Issue #624): каскад стер бы их молча
    "strategy_topic_note": BLOCK,  # комментарии клиента к темам плана (миграция 0097): каскад стер бы их молча
    "strategy_topic_pin": BLOCK,  # замена темы из резерва, решение клиента (миграция 0097): каскад стер бы ее молча
    "strategy_topic_ymyl": BLOCK,  # ymyl тем, названный человеком (PR #833, миграция 0078): каскад стер бы его молча
    # восстанавливает одна кнопка или человек сам: подключение Яндекса, проба сайта; одноразовый код привязки чата тоже
    # уходит каскадом, но его выдача пишет audit_log (BLOCK), поэтому на деле такой клиент остается
    "connection": DROP,
    "site_probe": DROP,
    # «О компании» с автозаполнением (решение 935): черновик, решения по предложениям и журнал подтверждений это ввод и
    # решения клиента, каскад при слиянии стер бы их молча; запуски и факты восстанавливает новый обход сайта
    "company_profile_draft": BLOCK,
    "company_profile_change": BLOCK,
    "company_profile_confirm": BLOCK,
    "company_profile_run": DROP,
    "company_profile_fact": DROP,
    "site_plan": DROP,  # последний план оптимизации сайта (решение 96): строится заново кнопкой
    # индекс страниц сайта для стратегии (Issue #624): заново наполняет следующий запуск плана оптимизации
    "site_index": DROP,
    "site_index_page": DROP,
    # популярные запросы Вебмастера (Issue #679): снимок соберет заново сборщик; уходит вместе с подключением Яндекса
    "wm_query": DROP,
    "search_split": DROP,  # переходы по названию компании (Issue #2055): посчитает заново сборщик
    # подробности Вебмастера: диагностика, события страниц, внешние ссылки (Issue #973): снимок соберет заново сборщик
    "wm_snapshot": DROP,
    "notify_link_code": DROP,
}


def _was_staff(db: Session, user_id) -> bool:
    """Бывший сотрудник: роль уже снята, но журналы ссылаются на него. Удаление аккаунта стерло бы его входы в режиме
    поддержки (каскад) и имя в записях о чужих клиентах (Issue #638, A6-08)."""
    return bool(db.scalar(select(or_(
        select(SupportSession.id).where(SupportSession.admin_user_id == user_id).exists(),
        select(PlatformAuditLog.id).where(PlatformAuditLog.actor_user_id == user_id,
                                          PlatformAuditLog.actor_role.in_(("admin", "super_admin"))).exists(),
        select(PlatformAuditLog.id).where(PlatformAuditLog.object_id == str(user_id),
                                          PlatformAuditLog.action.in_(("admin.grant", "admin.invite_used"))).exists(),
        select(AuditLog.id).where(AuditLog.actor_user_id == user_id, AuditLog.actor_role == "admin").exists()))))


def client_rows(name: str, client_id, *, skip: tuple[str, ...] = ()):
    """Есть ли у клиента строки таблицы из MERGE_RULES. Запись о просмотре сотрудником (support.view с team) не в счет:
    ее оставляет открытая карточка, своих данных у клиента от этого не появилось. Вход поддержки в счет идет.
    skip: действия журнала, которые вызывающий тоже не считает данными."""
    table = Base.metadata.tables[name]
    rows = select(table.c.client_id).where(table.c.client_id == client_id)
    if name == "audit_log":
        rows = rows.where(not_(and_(table.c.action == "support.view", table.c.detail["team"].as_boolean().is_(True))))
        rows = rows.where(table.c.action.not_in(skip))
    return rows.exists()


def _droppable(db: Session, user: AppUser) -> bool:
    """Аккаунт можно удалить при слиянии: обычный клиент, не бывший сотрудник, не отключен, один клиент,
    где он единственный владелец, и у клиента нет ничего, что MERGE_RULES помечает как BLOCK (сайт, бриф, статьи,
    чат Telegram, отчет аудита, заявка на удаление, журнал выгрузки облачного брифа, блог, журнал действий
    кроме ответа на вопрос о письмах и просьбы о помощи, входы поддержки), статуса и записей finance (оплаты, метки
    операций, подсказки плательщика).
    Подключение Яндекса и проба сайта удаляются вместе с клиентом: их восстанавливает одна кнопка «Подключить»."""
    if user.platform_role != "client" or user.disabled_at is not None or _was_staff(db, user.id):
        return False
    clients = db.scalars(select(Membership.client_id).where(Membership.user_id == user.id)).all()
    if len(clients) > 1:
        return False
    if not clients:
        return True
    cid = clients[0]
    # блокировка клиента: параллельная запись сайта, брифа или статьи (она берет KEY SHARE на клиента) либо уже
    # закончилась и видна проверке ниже, либо будет ждать и упадет на удаленном клиенте, но не пропадет молча
    db.execute(select(Client.id).where(Client.id == cid).with_for_update())
    members = db.execute(select(Membership.user_id, Membership.role).where(Membership.client_id == cid)).all()
    if len(members) != 1 or members[0].role != "owner":
        return False
    if db.scalar(select(Client.status).where(Client.id == cid)) is not None:
        return False  # статус аккаунта задан админом (Issue #93): учет компании при слиянии не теряем
    # записи finance (Issue #93, #362): учет компании, такой клиент не пустой. Единственное разрешенное обращение к
    # finance вне маршрутов раздела (docs/ADMIN.md, раздел 3; исключение: test_only_finance_package_touches_...)
    if client_has_finance_records(db, cid):
        return False
    for name, rule in MERGE_RULES.items():
        if rule != BLOCK:
            continue
        # ответ на вопрос о письмах (решение 1858) дают на первом экране пустого аккаунта: это не данные. Просьба о
        # помощи тоже: само обращение в почте команды, а просит чаще всего тот, кто не смог подключиться
        if db.scalar(select(client_rows(name, cid, skip=("notify.mail", "help.sent")))):
            return False
    # доступ Google последним: у клиента с сайтом строку подключения держит сборщик чисел и ждет клиента, до нее не
    # доходим (Issue #1514). Каскад стер бы токены, не отозвав их у Google (в аккаунте клиента осталось бы согласие
    # Echo AI, а отозвать его нечем), поэтому такой клиент не пустой; сначала «Отключить» (приемка PR 339, F5)
    # FOR UPDATE без фильтра по статусу: строка, которую переподключение уже обновило до active, но еще не
    # зафиксировало, по условию status != 'revoked' была бы пропущена без ожидания (приемка PR 425, N2)
    google = db.scalars(
        select(Connection.status)
        .where(Connection.client_id == cid, Connection.provider == "google")
        .with_for_update()
    ).all()
    if any(status != "revoked" for status in google):
        return False
    return True


def _drop_account(db: Session, user: AppUser):
    """Удалить пустой аккаунт после слияния: его клиента (каскадом подключение, пробу) и человека (сессии, коды).
    Согласия не теряются: факт согласия переносит вызывающий код."""
    clients = db.scalars(select(Membership.client_id).where(Membership.user_id == user.id)).all()
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    known_sessions.forget_user(user.id)
    for cid in clients:
        db.execute(delete(Client).where(Client.id == cid))
    db.delete(user)
    db.flush()


def _move_consents(db: Session, src: AppUser, dst: AppUser):
    have = set(db.execute(select(Consent.kind, Consent.version).where(Consent.user_id == dst.id)).all())
    for c in db.scalars(select(Consent).where(Consent.user_id == src.id)).all():
        if (c.kind, c.version) not in have:
            db.add(Consent(user_id=dst.id, kind=c.kind, version=c.version, accepted_at=c.accepted_at))


def _move_code_counts(db: Session, src: AppUser, dst: AppUser):
    """Пределы кодов привязки (email_auth) считаются по строкам, а строки ушли бы вместе с аккаунтом: человек тот же,
    счет остается за ним. Сами коды больше не действуют."""
    db.execute(update(EmailChallenge).where(EmailChallenge.user_id == src.id)
               .values(user_id=dst.id, expires_at=func.least(EmailChallenge.expires_at, now())))


def _set_identity(user: AppUser, email=None, yandex=None):
    # имя, которое вход по почте взял из адреса (часть до @), следует за адресом: иначе после смены почты или привязки
    # Яндекс ID именем владельца в админке осталась бы часть прежнего адреса (решение 949, client_contacts.name_known)
    from_address = bool(user.email) and user.display_name == _name_from_email(user.email)
    if email is not None:
        user.email, user.email_verified_at = email, now()
        if from_address:
            user.display_name = _name_from_email(email)
    if yandex is not None:
        if from_address and getattr(yandex, "display_name", None):
            user.display_name = yandex.display_name
        if user.yandex_uid != yandex.uid:  # адрес из прежнего Яндекс ID (решение 949) к новому не относится
            user.yandex_email, user.yandex_email_at = None, None
        user.yandex_uid, user.yandex_login = yandex.uid, yandex.login


class Linked(NamedTuple):
    user: AppUser  # аккаунт, с которым дальше работает сессия
    merged: bool  # было ли слияние
    added: bool  # у этого аккаунта появился новый или другой способ входа


def _note_linked(db: Session, user: AppUser, action: str, **detail):
    """След нового способа входа, как у отвязки (account_routes): без адреса и логина. Без commit."""
    db.add(PlatformAuditLog(actor_user_id=user.id, actor_role=user.platform_role, action=action,
                            object_id=str(user.id), detail=detail or None))


def link_identity(db: Session, current: AppUser, *, email: str | None = None, yandex=None) -> Linked:
    """Привязать к вошедшему человеку способ входа, который он только что подтвердил (код из письма или вход в
    Яндекс в этой же сессии). Новый способ входа оставляет запись в журнале платформы в той же транзакции.

    Совпадение никогда не угадывается: привязка только после подтверждения. Если способ уже у другого аккаунта, это
    дубль одного человека (он доказал владение обоими): пустой аккаунт удаляется, способ остается у аккаунта с данными.
    Оба с данными, админская роль или отключенный аккаунт: merge_needs_support, объединяет поддержка вручную.
    Если удаляется текущий аккаунт, его прежний способ входа НЕ переносится: сессия могла быть открыта давно, а
    перенос дал бы владельцу старой сессии вход в аккаунт с данными. Человек добавит его заново в настройках.
    """
    if (email is None) == (yandex is None):
        raise ValueError("нужен ровно один способ входа")
    action = "account.email_linked" if email is not None else "account.yandex_linked"
    current_id = current.id
    for attempt in (1, 2):
        if email is not None:
            other_id = db.scalar(select(AppUser.id).where(AppUser.email == email))
        else:
            other_id = db.scalar(select(AppUser.id).where(AppUser.yandex_uid == yandex.uid))
        ids = sorted({current.id} | ({other_id} if other_id else set()))
        # блокировка обоих по порядку id: две встречные привязки не взаимоблокируются
        locked = {u.id: u for u in db.scalars(select(AppUser).where(AppUser.id.in_(ids)).order_by(AppUser.id)
                                               .with_for_update().execution_options(populate_existing=True))}
        me = locked.get(current.id)
        if me is None or me.disabled_at is not None:
            db.rollback()
            raise LinkError("disabled")
        other = locked.get(other_id) if other_id else None
        if other is not None and (other.email != email if email else other.yandex_uid != yandex.uid):
            db.rollback()
            continue  # способ сменил владельца между поиском и блокировкой: еще раз
        try:
            if other is None or other.id == me.id:
                if yandex is not None and me.yandex_uid not in (None, yandex.uid):
                    db.rollback()
                    raise LinkError("already_linked")
                # по строке под блокировкой: способ мог добавить соседний запрос, пока мы ее ждали
                added = me.email != email if email is not None else me.yandex_uid != yandex.uid
                changed = {"replaced": True} if email is not None and me.email is not None else {}
                _set_identity(me, email=email, yandex=yandex)
                if added:
                    _note_linked(db, me, action, **changed)
                db.commit()
                return Linked(me, False, added)
            if other.disabled_at is not None or "client" != me.platform_role or "client" != other.platform_role:
                db.rollback()  # отключенный или админ: объединяет поддержка вручную (решение 50)
                raise LinkError("merge_needs_support")
            if _droppable(db, other) and not (yandex is not None and me.yandex_uid is not None):
                _move_consents(db, other, me)
                _move_code_counts(db, other, me)
                _drop_account(db, other)
                changed = {"replaced": True} if email is not None and me.email is not None else {}
                _set_identity(me, email=email, yandex=yandex)
                _note_linked(db, me, action, merged=True, **changed)
                keep, dropped = me, other.id
            elif _droppable(db, me):
                _move_consents(db, me, other)
                _move_code_counts(db, me, other)
                _drop_account(db, me)
                keep, dropped = other, me.id
            else:
                db.rollback()
                raise LinkError("merge_needs_support")
            keep.last_login_at = now()
            db.commit()
            log.info("Аккаунты объединены: удален %s, остался %s", dropped, keep.id)
            return Linked(keep, True, keep.id == current_id)
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise LinkError("merge_needs_support") from None
    raise LinkError("merge_needs_support")


_BROWSERS = (("YaBrowser", "Яндекс Браузер"), ("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
             ("Chrome/", "Chrome"), ("Safari/", "Safari"))
_SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
            ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"), ("Linux", "Linux"))


def device_label(user_agent: str | None) -> str | None:
    """Грубое название устройства для списка сеансов («Chrome, Windows»). Сам User-Agent не хранится (Issue #889)."""
    ua = (user_agent or "")[:512]
    browser = next((name for mark, name in _BROWSERS if mark in ua), None)
    system = next((name for mark, name in _SYSTEMS if mark in ua), None)
    label = ", ".join(x for x in (browser, system) if x)
    return label or None


def create_session(db: Session, user: AppUser, settings: Settings, method: str | None = None,
                   device: str | None = None) -> str:
    """method: yandex, email, password, merge (слияние выдало новый сеанс); device: device_label(User-Agent)."""
    person_first(db, user.id)  # раньше чужих строк чистки: снятие роли держит человека и ждет его сеансы (Issue #1514)
    db.execute(delete(UserSession).where(UserSession.expires_at < now()))  # чистка брошенных сессий
    raw = secrets.token_urlsafe(TOKEN_BYTES)  # длиннее прежних 43 знаков: по прежнему имени cookie не примется
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=now() + timedelta(days=settings.session_days),
            method=method,
            device=(device or None) and device[:64],
        )
    )
    db.commit()
    known_sessions.mark(raw, admin=user.platform_role in ("admin", "super_admin"), user_id=user.id,
                        ttl=settings.session_days * 86400)
    return raw


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=now().tzinfo)


def user_for_session(db: Session, raw: str | None, settings: Settings):
    """Вернуть (пользователь, сессия, продлена ли) или None. Роль и отключение читаются из базы на каждый запрос."""
    if not raw:
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == hash_token(raw)))
    if sess is None:
        known_sessions.forget(raw)
        return None
    current = now()
    hard_limit = _aware(sess.created_at) + timedelta(days=ABSOLUTE_SESSION_DAYS)
    if _aware(sess.expires_at) <= current or hard_limit <= current:
        db.delete(sess)
        db.commit()
        known_sessions.forget(raw)
        return None
    user = db.get(AppUser, sess.user_id)
    if user is None or user.disabled_at is not None:
        known_sessions.forget(raw)
        return None
    touched = current - _aware(sess.last_seen_at) > TOUCH_EVERY
    if touched:
        sess.last_seen_at = current
        sess.expires_at = min(current + timedelta(days=settings.session_days), hard_limit)
        db.commit()
    # приоритет в ограничителях запросов и бюджете тел (Issue #715): слой ASGI в базу не ходит, а сверяет cookie с
    # набором живых сессий; срок записи равен сроку сессии
    known_sessions.mark(raw, admin=user.platform_role in ("admin", "super_admin"), user_id=user.id,
                        ttl=max(1.0, (min(_aware(sess.expires_at), hard_limit) - current).total_seconds()))
    return user, sess, touched


def load_sessions(limit: int = KNOWN_MAX) -> int:
    """Занести в набор `source_limit.sessions` все живые сессии (при запуске службы и повторно, пока база не ответит;
    Issue #715, #775): не просроченные, не старше абсолютного срока, у не отключенных людей. У одного человека не больше
    `per_user` самых свежих по последнему запросу, всего не больше limit самых свежих. Возвращает число прочитанных
    записей. Ничего не продлевает и не удаляет."""
    with known_sessions.loading():  # до чтения: выход во время загрузки не должен вернуться в набор
        current = now()
        with session_factory()() as db:
            live = (
                select(UserSession.token_hash, UserSession.expires_at, UserSession.created_at, UserSession.user_id,
                       UserSession.last_seen_at, AppUser.platform_role,
                       func.row_number().over(partition_by=UserSession.user_id,
                                              order_by=UserSession.last_seen_at.desc()).label("place"))
                .join(AppUser, AppUser.id == UserSession.user_id)
                .where(UserSession.expires_at > current,
                       UserSession.created_at > current - timedelta(days=ABSOLUTE_SESSION_DAYS),
                       AppUser.disabled_at.is_(None))
                .subquery())
            rows = db.execute(
                select(live).where(live.c.place <= known_sessions.per_user)
                .order_by(live.c.last_seen_at.desc()).limit(limit)).all()
        loaded = []
        for row in rows:
            end = min(_aware(row.expires_at), _aware(row.created_at) + timedelta(days=ABSOLUTE_SESSION_DAYS))
            loaded.append((bytes(row.token_hash), row.platform_role in ("admin", "super_admin"), row.user_id,
                           max(1.0, (end - current).total_seconds())))
        known_sessions.load(loaded)
    return len(rows)


def end_user_sessions(db: Session, user_id, keep_session_id=None) -> int:
    """Закрыть сеансы человека, кроме keep_session_id (смена пароля, отвязка способа входа, отзыв доступа). Снимает их
    из набора живых сессий ограничителя (Issue #715) и закрывает открытый режим поддержки, если сеанс не сохраняется.
    Без commit. Возвращает число закрытых."""
    from echo_api import support as support_mod

    where = [UserSession.user_id == user_id]
    if keep_session_id is not None:
        where.append(UserSession.id != keep_session_id)
    else:
        support_mod.end_open(db, user_id)
    ended = db.execute(delete(UserSession).where(*where)).rowcount
    known_sessions.forget_user(user_id)
    if keep_session_id is not None:
        kept = db.get(UserSession, keep_session_id)
        if kept is not None:  # оставленный сеанс возвращается в набор сразу, а не при следующем запросе
            left = max(1.0, (_aware(kept.expires_at) - now()).total_seconds())
            user = db.get(AppUser, user_id)
            known_sessions.mark_hash(bytes(kept.token_hash), admin=user is not None and user.platform_role in (
                "admin", "super_admin"), user_id=user_id, ttl=left)
    return ended


def sign_in_password(db: Session, user: AppUser, settings: Settings) -> AppUser:
    """Вход по верному паролю (пароль проверен вызывающим). Аккаунт не создается: пароль есть только у человека с
    подтвержденной почтой. Отключенный: disabled; super_admin пароля не имеет (use_yandex, как вход по почте)."""
    if user.disabled_at is not None:
        raise AuthError("disabled")
    if user.platform_role == "super_admin":
        raise AuthError("use_yandex")
    user.last_login_at = now()
    invited = access.apply_on_login(db, user, False)
    if mfa.required(user) and not mfa.enrolled(mfa._row(db, user.id)):
        # админ входит паролем только с приложением для кодов (решение 900, приемка PR 900 Н2); роль по приглашению
        # не выдается этим входом: откат, человек входит по коду из письма
        db.rollback()
        raise AuthError("admin_needs_totp")
    _record_consents(db, user, settings.consent_version)
    db.commit()
    if invited:  # роль admin выдана по приглашению: владельцу в Telegram, после фиксации (решение 112)
        alerts.send_async(alerts.ADMIN_INVITE_USED_TEXT)
    return user


def seconds_left(sess: UserSession) -> int:
    """Сколько секунд осталось сессии: столько живет cookie после продления."""
    return max(0, int((_aware(sess.expires_at) - now()).total_seconds()))


def end_session(db: Session, raw: str | None):
    if raw:
        db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(raw)))
        db.commit()
        known_sessions.forget(raw)


def lock_owner(db: Session, user_id, client_id) -> bool:
    """Человек все еще владелец проекта и не отключен. Пока отвечал внешний сервис, проект могли передать другому
    сотруднику (project_handoff_routes). Строки человека и клиента держим до конца транзакции в том же порядке, что
    и передача, поэтому после проверки владелец уже не сменится. key_share: чужие вставки со ссылкой на эти строки
    не ждут, иначе сборщик, держащий подключение, и мы ждали бы друг друга."""
    user = db.scalar(select(AppUser).where(AppUser.id == user_id).with_for_update(key_share=True)
                     .execution_options(populate_existing=True))
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(key_share=True))
    return user is not None and user.disabled_at is None and db.scalar(select(Membership.user_id).where(
        Membership.user_id == user_id, Membership.client_id == client_id, Membership.role == "owner")) is not None


def client_for_user(db: Session, user: AppUser, requested=None):
    """Клиент берется из членства пользователя. requested (id) допустим только если пользователь в нем состоит."""
    rows = db.execute(
        select(Client, Membership.role)
        .join(Membership, Membership.client_id == Client.id)
        .where(Membership.user_id == user.id)
        .order_by(Client.created_at, Client.id)
    ).all()
    for client, role in rows:
        if requested is None or str(client.id) == str(requested):
            return client, role
    return None
