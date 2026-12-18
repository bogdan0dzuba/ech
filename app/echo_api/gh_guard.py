"""Репозитории продукта Echo AI под охраной (решение 895, (1); docs/SITE-REPO-ISOLATION.md, раздел 3, часть 3).

Приложение Echo AI в GitHub и ключ клиента пишут в репозиторий сайта. Владелец ставит приложение на свой аккаунт, где
лежат и репозитории продукта (`ech`, `ech-content`), а изменить установку на GitHub сервер не может. Поэтому сервер
сам не привязывает и не пишет в репозитории продукта:

- `repo_protected`: номер репозитория (`repository_id`) из запрета: `ech` (публичный номер, зашит в код) и номера из
  `ECHO_GH_PROTECTED_REPO_IDS` (например `ech-content`). Действует в любом аккаунте, в том числе после переноса;
- `repo_not_allowed`: репозиторий аккаунта под охраной (номер аккаунта `owner.id`: владелец `ech` зашит в код,
  остальные в `ECHO_GH_GUARDED_ACCOUNTS`), которого нет в разрешенном списке `ECHO_GH_GUARDED_REPO_IDS` (репозиторий
  статей, например `echo-ai-blog`). Будущие репозитории продукта закрыты сами.

Сверка по номерам, а не по именам: переименование и перенос не открывают репозиторий. Пустые переменные защиту не
выключают, а только добавляют номера. Неверное значение переменной (не число) пропускается, а не открывает доступ.
Номера аккаунтов и репозиториев клиентов в публичный `ech` не пишутся (решение 83): только в `/etc/echo/api.env`.
Исключение: собственный закрытый репозиторий статей Echo AI `echo-ai-blog` (решение 895, вариант 1 владельца
18.12.2026) разрешен в коде, как зашит и `ech`: это наш репозиторий, а не клиента, и блог echo-ai.tech не ждет
правки сервера.
"""
import os
import re

# публичные номера GitHub: аккаунт владельца репозитория `ech` и сам `ech` (GET /repos/bogdan0dzuba/ech: owner.id, id)
DEFAULT_GUARDED_ACCOUNTS = frozenset({90786425})
DEFAULT_PROTECTED_REPOS = frozenset({1488787173})
# закрытый репозиторий статей echo-ai.tech `bogdan0dzuba/echo-ai-blog` (GET /repos/...: id), один разрешенный в коде
DEFAULT_ALLOWED_REPOS = frozenset({1502175425})
PROTECTED = "repo_protected"
NOT_ALLOWED = "repo_not_allowed"
REASONS = (PROTECTED, NOT_ALLOWED)
_ID = re.compile(r"^[1-9][0-9]{0,11}$")


def _ids(name: str) -> frozenset[int]:
    raw = os.getenv(name) or ""
    return frozenset(int(x) for x in (p.strip() for p in raw.split(",")) if _ID.match(x))


def guarded_accounts() -> frozenset[int]:
    return DEFAULT_GUARDED_ACCOUNTS | _ids("ECHO_GH_GUARDED_ACCOUNTS")


def protected_repos() -> frozenset[int]:
    return DEFAULT_PROTECTED_REPOS | _ids("ECHO_GH_PROTECTED_REPO_IDS")


def allowed_repos() -> frozenset[int]:
    # запрет сильнее разрешения: номер `ech` в разрешенном списке ничего не открывает
    return (DEFAULT_ALLOWED_REPOS | _ids("ECHO_GH_GUARDED_REPO_IDS")) - protected_repos()


def verdict(repository_id, owner_id) -> str | None:
    """Причина отказа или None. Номер репозитория или аккаунта не прочитан (не целое > 0): репозиторий не привязываем
    (`repo_not_allowed`): без номера нельзя доказать, что это не продукт."""
    if not isinstance(repository_id, int) or isinstance(repository_id, bool) or repository_id <= 0:
        return NOT_ALLOWED
    if repository_id in protected_repos():
        return PROTECTED
    if not isinstance(owner_id, int) or isinstance(owner_id, bool) or owner_id <= 0:
        return NOT_ALLOWED
    if owner_id in guarded_accounts() and repository_id not in allowed_repos():
        return NOT_ALLOWED
    return None


def of_repo(data) -> str | None:
    """Причина по ответу `GET /repos/{owner}/{repo}` (поля `id` и `owner.id`)."""
    if not isinstance(data, dict):
        return NOT_ALLOWED
    owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    return verdict(data.get("id"), owner.get("id"))
