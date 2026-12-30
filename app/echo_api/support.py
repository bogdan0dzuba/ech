"""Режим «поддержка» (Issue #90, docs/ADMIN.md раздел 3а): админ смотрит кабинет клиента только на чтение.

Сессия поддержки живет в своей cookie `echo_support` рядом с обычной сессией админа, в базе только sha256 токена.
Проверки в одном месте: `current` (клиентские маршруты) вызывает `restrict`, `require_admin` отвечает 403
`support_mode`. Записей в режиме нет, список разрешенных GET явный, каждый запрос идет в журнал (метод, шаблон
маршрута; код ответа до записи неизвестен), содержимое ответов не пишется."""
import re
import secrets
from datetime import timedelta

from fastapi import HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from echo_api import access, hidden_projects
from echo_api import auth_service as svc
from echo_api.db_locks import person_first
from echo_api.models import AppUser, AuditLog, Client, PlatformAuditLog, SupportSession, now

COOKIE = "echo_support"
TTL = timedelta(minutes=30)
ADMIN_ROLES = ("admin", "super_admin")
# Разрешенные GET клиентского кабинета (новый маршрут добавляется сюда осознанно).
# Подключения (кроме статуса доступа WordPress без пароля), способы входа, Telegram и маршруты Вебмастера
# (код подтверждения, токены клиента) не входят;
# /api/site/health и /api/site/plan отдают только состояние, числа и найденное на сайте, без кодов и токенов.
# /api/site/traffic-sources (Issue #613, #746, решение 149 п. 7): только числа Метрики по дням, Яндекс маршрут не
# вызывает. Данных Google (Search Console, GA4) в ответе нет: `report` их не читает. Добавление GA4 в этот ответ требует
# скрытия для поддержки (решение 110), как `hide_google_numbers` у /api/site/health.
# /api/site/edit (Issue #365) только состояние: разрешение, предложения, журнал; согласие и откат поддержка не дает.
# /api/site/setup (Issue #1207): ход настройки и журнал без токенов; код подтверждения Вебмастера поддержке скрыт.
ALLOWED_GET = ("/api/me", "/api/site/probe", "/api/site/health", "/api/site/traffic-sources", "/api/site/plan",
               "/api/site/pages",  # страницы сайта по данным Метрики (решение 872): числа Метрики, не Google
               "/api/site/page-edit",  # правка вышедших страниц (Issue #1359): заголовки и состояния, чисел Google нет
               "/api/site/page-merge",  # объединение страниц: адреса, заголовки и состояния, чисел Google нет
               "/api/site/edit", "/api/site/setup", "/api/brief",
               "/api/articles", "/api/connections/wordpress",  # статус доступа WordPress без пароля (решение 76)
               "/api/publish-connection",  # единый статус подключения публикации: коды причин без секретов
               "/api/strategy",  # стратегия сайта: поддержка только читает (docs/STRATEGY.md, раздел 6)
               "/api/package",  # тариф и пакет статей клиента, только чтение (Issue #601; цен в ответе нет)
               "/api/reports/weekly",  # недельный отчет клиенту (Issue #719): части Google без чисел (решение 110)
               "/api/reports/monthly",  # месячный отчет клиенту (Issue #1315): то же правило
               "/api/home/results",  # результаты Echo AI для Главной (Issue #865): числа Google скрыты (решение 110)
               "/api/analysis",  # этапы анализа (решение 958): у Google только состояния, без чисел (решение 110)
               # «О компании» (решение 935): черновик, предложения и источники (GET /api/company-profile, /changes,
               # /sources); чисел Google нет, решение 110 не затронуто; запись поддержке закрыта (support_read_only)
               "/api/company-profile")
# Только точные пути. Вклад скрывает Google (решение 110), визиты используют только Метрику.
ALLOWED_EXACT_GET = ("/api/site/articles-contribution", "/api/site/article-visits")
# Внутри разрешенного префикса: заявка на удаление данных клиента (Issue #195) поддержке не видна, как и подключения
DENIED_GET = ("/api/me/deletion-request",)


# Кабинет клиента у сотрудника без режима поддержки (решение 1666): то, что видит клиент. Нет в списке: «Страницы в
# поиске» и «Что изменили сами» (числа Google), заявка на удаление, личные выборы владельца.
VIEWER_GET = (*ALLOWED_GET, *ALLOWED_EXACT_GET, "/api/ai-bots", "/api/ai-panel", "/api/audit/reports", "/api/blog",
              "/api/connections", "/api/published", "/api/publishing", "/api/repo-access", "/api/site/articles",
              "/api/site/articles-ai",  # числа Google скрыты (решение 110, Issue #2036)
              "/api/site/articles-reading", "/api/site/google/add", "/api/site/post-results", "/api/site/webmaster")


def start_session(db: Session, admin: AppUser, client: Client, reason: str) -> str:
    """Закрывает прежнюю сессию админа, создает новую. Возвращает токен для cookie; commit делает вызывающий."""
    moment = now()
    person_first(db, admin.id)  # отключение админа держит его строку и ждет эту сессию (Issue #1514)
    db.execute(update(SupportSession).where(SupportSession.admin_user_id == admin.id,
                                            SupportSession.ended_at.is_(None)).values(ended_at=moment))
    raw = secrets.token_urlsafe(32)
    sess = SupportSession(admin_user_id=admin.id, client_id=client.id, token_hash=svc.hash_token(raw), reason=reason,
                          created_at=moment, expires_at=moment + TTL)
    db.add(sess)
    db.flush()
    db.add(PlatformAuditLog(actor_user_id=admin.id, actor_role=admin.platform_role, action="support.start",
                            object_id=str(client.id), detail={"support_session_id": str(sess.id), "reason": reason}))
    # клиент видит, что поддержка смотрела кабинет (доступ к данным не должен быть тайным)
    db.add(AuditLog(client_id=client.id, actor_user_id=admin.id, actor_role="admin", action="support.view",
                    object_id=str(sess.id), detail={}, created_at=moment))
    return raw


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_reason(text: str) -> str:
    """Причина входа: пробелы схлопываются; пусто, длиннее 500, суррогат или управляющие символы дают 400."""
    reason = " ".join(text.split())
    if not reason:
        raise HTTPException(400, "reason_required")
    if len(reason) > 500:
        raise HTTPException(400, "reason_too_long")
    try:
        reason.encode("utf-8")  # одиночный суррогат дал бы 500 в psycopg
    except UnicodeEncodeError:
        raise HTTPException(400, "invalid_reason") from None
    if _CONTROL.search(reason):
        raise HTTPException(400, "invalid_reason")
    return reason


def active(db: Session, request: Request, user: AppUser | None) -> SupportSession | None:
    """Действующая сессия поддержки этого админа: токен из cookie, не завершена, не истекла, роль еще админская."""
    raw = request.cookies.get(COOKIE)
    if not raw or user is None or user.platform_role not in ADMIN_ROLES:
        return None
    sess = db.scalar(select(SupportSession).where(SupportSession.token_hash == svc.hash_token(raw)))
    if sess is None or sess.admin_user_id != user.id or sess.ended_at is not None:
        return None
    if user.platform_role != "super_admin" and "clients" not in access.sections_of(db, user):
        return None  # раздел «Клиенты» отнят: доступ к кабинету клиента прекращается сразу, не через 30 минут
    if user.platform_role != "super_admin" and sess.client_id in hidden_projects.ids(db):
        return None  # проект скрыли, пока его смотрели
    if svc._aware(sess.expires_at) <= now():
        return None
    return sess


def end_session(db: Session, sess: SupportSession, admin: AppUser) -> None:
    sess.ended_at = now()
    db.add(PlatformAuditLog(actor_user_id=admin.id, actor_role=admin.platform_role, action="support.end",
                            object_id=str(sess.client_id), detail={"support_session_id": str(sess.id)}))


def _under(path: str, prefixes) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def outside_cabinet(request: Request) -> bool:
    """Запрос не о данных клиента: кто вошел и способы входа самого сотрудника."""
    return request.url.path == "/api/me" or _under(request.url.path, ("/api/account",))


def restrict_viewer(request: Request) -> None:
    """Кабинет клиента, открытый сотрудником: только чтение и только разрешенные маршруты. Способы входа сотрудника
    (`/api/account`) не относятся к клиенту: они работают из любого кабинета."""
    if _under(request.url.path, ("/api/account",)):
        return
    if request.method not in ("GET", "HEAD"):
        raise HTTPException(403, "view_only")
    path = request.url.path.rstrip("/") or "/"
    if _under(path, DENIED_GET) or not _under(path, VIEWER_GET):
        raise HTTPException(403, "support_forbidden")


def restrict(db: Session, request: Request, sess: SupportSession, admin: AppUser) -> None:
    """Только чтение и только разрешенные маршруты; каждый пропущенный запрос пишется в журнал."""
    if request.method not in ("GET", "HEAD"):
        raise HTTPException(403, "support_read_only")
    path = request.url.path.rstrip("/") or "/"
    if _under(path, DENIED_GET) or not (path in ALLOWED_EXACT_GET or _under(path, ALLOWED_GET)):
        raise HTTPException(403, "support_forbidden")
    route = request.scope.get("route")
    template = getattr(route, "path", path)  # шаблон маршрута: идентификаторы статей в журнал не попадают
    db.add(PlatformAuditLog(actor_user_id=admin.id, actor_role=admin.platform_role, action="support.request",
                            object_id=str(sess.client_id),
                            detail={"support_session_id": str(sess.id), "method": request.method, "route": template}))
    db.commit()


def end_open(db: Session, admin_user_id, reason: str = "logout", client_id=None) -> int:
    """Закрывает все незавершенные сессии поддержки админа (выход из аккаунта, смена аккаунта в браузере: reason
    account_switch) и пишет support.end. client_id: только у этого клиента (передача проекта). Без commit."""
    admin = db.get(AppUser, admin_user_id)
    query = select(SupportSession).where(SupportSession.admin_user_id == admin_user_id,
                                         SupportSession.ended_at.is_(None))
    if client_id is not None:
        query = query.where(SupportSession.client_id == client_id)
    rows = db.scalars(query).all()
    for sess in rows:
        sess.ended_at = now()
        db.add(PlatformAuditLog(actor_user_id=admin_user_id, actor_role=admin.platform_role if admin else "admin",
                                action="support.end", object_id=str(sess.client_id),
                                detail={"support_session_id": str(sess.id), "reason": reason}))
    return len(rows)
