"""Аварийный сброс приложения TOTP суперадмина на сервере (Issue #64): `python -m echo_api.totp_admin reset-super`.

Нужен, когда суперадмин потерял телефон и все коды восстановления: из интерфейса его приложение не сбросить никому
(админ не может менять суперадмина, а сам он без кода в админку не войдет). Запуск только на сервере, с переменными
службы (DATABASE_URL), владельцем (решение 60: доступ root на сервере у владельца). Команда удаляет приложение и коды,
закрывает все сессии суперадмина и пишет запись в журнал платформы. После нее владелец входит через Яндекс ID без
кода (второй фактор добровольный, решение 93) и при желании в первые 10 минут подключает новое приложение. Ничего
секретного не печатает.
"""
import sys

from sqlalchemy import delete, select

from echo_api import mfa
from echo_api.database import session_factory
from echo_api.models import AppUser, PlatformAuditLog, UserSession


def reset_super(db) -> int:
    user = db.scalar(select(AppUser).where(AppUser.platform_role == "super_admin").with_for_update())
    if user is None:
        print("суперадмина нет: сбрасывать нечего")
        return 1
    removed = mfa.reset(db, user.id)
    ended = db.execute(delete(UserSession).where(UserSession.user_id == user.id)).rowcount
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="admin.totp_reset", object_id=str(user.id),
                            detail={"source": "server_command", "sessions_ended": ended, "totp_removed": removed}))
    db.commit()
    print("приложение суперадмина %s, закрыто сессий: %d" % ("сброшено" if removed else "не было подключено", ended))
    return 0


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["reset-super"]:
        print("использование: python -m echo_api.totp_admin reset-super")
        return 2
    with session_factory()() as db:
        return reset_super(db)


if __name__ == "__main__":
    raise SystemExit(main())
