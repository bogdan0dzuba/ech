"""Cookie сеанса кабинета: имя, чтение, запись и стирание в одном месте (решение 2029, docs/ACCOUNT-SWITCH.md).

На сервере cookie называется `__Host-echo_session`: такое имя браузер принимает только по https, с путем / и без
Domain, то есть только от самого api., а не от соседнего поддомена. В разработке по http (ECHO_COOKIE_SECURE=0) браузер
такое имя не примет, там остается прежнее `echo_session`.

Прежнее имя на сервере пока читается, чтобы вошедшие не вылетели: первый же ответ /api/me выдает им cookie с новым
именем. Правила перехода:
- есть новое имя: прежнее не читается совсем, даже если сеанс по новому закончился;
- по прежнему имени годится только ключ прежней длины: у сеансов, выданных после перехода, он длиннее;
- после LEGACY_UNTIL прежнее имя не читается (cookie живет 30 дней от последнего продления).
Прежняя cookie при переходе не стирается: откат выката не выбросит людей. Ее стирает выход.

Разбор свой, а не starlette: имя сравнивается точно, вокруг него допустимы только пробел и табуляция. Две cookie с одним
именем это отказ: какая из них своя, не узнать.
"""
from datetime import UTC, datetime

from fastapi import Response

from echo_api.config import Settings

HOST_PREFIX = "__Host-"
LEGACY_NAME = "echo_session"
HOST_NAME = HOST_PREFIX + LEGACY_NAME
TOKEN_BYTES = 36  # ключ нового сеанса: 48 знаков
LEGACY_TOKEN_LEN = 43  # token_urlsafe(32) у сеансов, выданных до перехода
LEGACY_UNTIL = datetime(2027, 2, 15, tzinfo=UTC)


def _now() -> datetime:
    return datetime.now(UTC)


def values(scope, name: str) -> list[str]:
    """Все значения cookie с этим именем из заголовков запроса. Вокруг имени убираются только пробел и табуляция."""
    found = []
    for header, value in scope.get("headers", ()):
        if header == b"cookie":
            for part in value.decode("latin-1").split(";"):
                key, eq, val = part.strip(" \t").partition("=")
                if eq and key == name:
                    found.append(val)
    return found


def single(scope, name: str) -> str | None:
    found = values(scope, name)
    return found[0] if len(found) == 1 else None


def any_name(scope) -> str | None:
    """Ключ сеанса под любым из имен без правил перехода: только для слоев, которые прав не дают (source_limit)."""
    return single(scope, HOST_NAME if values(scope, HOST_NAME) else LEGACY_NAME)


def token(scope, settings: Settings) -> str | None:
    """Ключ сеанса из запроса или None."""
    if not settings.cookie_secure:
        return single(scope, LEGACY_NAME)
    if values(scope, HOST_NAME):
        return single(scope, HOST_NAME)
    raw = single(scope, LEGACY_NAME)
    return raw if raw and len(raw) == LEGACY_TOKEN_LEN and _now() < LEGACY_UNTIL else None


def outdated(scope, settings: Settings) -> bool:
    """Сеанс пришел под прежним именем: ответ должен выдать cookie с новым."""
    return settings.cookie_secure and not values(scope, HOST_NAME)


def host_name(name: str, settings: Settings) -> str:
    """Имя cookie, которую ставит только сам api.; путь у нее обязан быть /."""
    return HOST_PREFIX + name if settings.cookie_secure else name


def put_session(response: Response, raw: str | None, settings: Settings, max_age: int) -> None:
    response.set_cookie(host_name(LEGACY_NAME, settings), raw or "", max_age=max_age, path="/", httponly=True,
                        secure=settings.cookie_secure, samesite="lax")


def drop(response: Response, name: str, settings: Settings) -> None:
    """Стереть cookie с путем /. Без Secure браузер не примет и стирание `__Host-`."""
    response.delete_cookie(name, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")


def drop_session(response: Response, settings: Settings) -> None:
    for name in dict.fromkeys((host_name(LEGACY_NAME, settings), LEGACY_NAME)):
        drop(response, name, settings)
