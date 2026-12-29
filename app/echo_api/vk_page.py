"""Прямая ссылка на ключи сообщества ВКонтакте по его адресу (слова Кати 29.12.2026, docs/VK.md).

Клиент вставляет ссылку на свое сообщество, мы узнаем номер и даем страницу «Работа с API». Номер из адреса вида
club123 берется без запросов. Короткое имя спрашиваем у ВКонтакте сервисным ключом приложения (vk_reader). Ссылка
строится только по номеру: с коротким именем она не открывается (E2E 29.12.2026, Issue #10). Ключа нет, ВКонтакте не
ответил или спрашивают слишком часто: ссылки нет, человек идет по меню. Ничего не сохраняется и не подключается.
"""
import re
import threading
import time

from echo_api import crypto, vk_reader

PAGE = "https://vk.ru/%s?act=tokens"
# те же правила в кабинете (web/src/vkChannel.ts) и на странице по ссылке (access_social_page)
_PREFIX = re.compile(r"^(https?://)?((www|m)\.)?vk\.(com|ru)/", re.I | re.A)
_NUMBER = re.compile(r"^(public|event|club)?([1-9][0-9]{0,14})$", re.I | re.A)
_NAME = re.compile(r"[a-z0-9_.]{2,64}", re.I | re.A)
_NOT_GROUP = re.compile(r"id[0-9]+|feed|im|groups|settings|.*\.(com|ru|me)", re.I | re.A)
WAIT = 5.0  # человек ждет кнопку
WINDOW, PER_WINDOW = 60.0, 10  # запросов к ВКонтакте на проект за окно: ключ общий на всех
_SLOTS = threading.BoundedSemaphore(2)
_recent: dict[str, list[float]] = {}
_lock = threading.Lock()


def name_in(address: str) -> str | None:
    """club123 или короткое имя из того, что вставил человек; None: это не адрес сообщества."""
    name = _PREFIX.sub("", address.strip()).removeprefix("@")
    name = re.split(r"[?#]", name)[0].rstrip("/")
    number = _NUMBER.fullmatch(name)
    if number:
        return "club" + number[2]
    if not _NAME.fullmatch(name) or not re.search(r"[a-z]", name, re.I | re.A) or _NOT_GROUP.fullmatch(name):
        return None
    return name


def _allowed(who: str) -> bool:
    with _lock:
        moment = time.monotonic()
        for key in [k for k, times in _recent.items() if moment - times[-1] >= WINDOW]:
            del _recent[key]
        times = [t for t in _recent.get(who, []) if moment - t < WINDOW]
        if len(times) >= PER_WINDOW:
            return False
        _recent[who] = [*times, moment]
        return True


def _ask(name: str, transport) -> int | None:
    """Номер сообщества, 0: такого сообщества нет, None: узнать не вышло."""
    try:
        key = vk_reader._saved_key()
    except crypto.CryptoError:
        return None
    if key is None:
        return None
    found, code = vk_reader._call(key, "groups.getById", {"group_id": name}, transport, time.monotonic() + WAIT)
    if code in (100, 125):  # неверный номер или имя сообщества: так отвечает на имя человека и на пустой адрес
        return 0
    groups = found.get("groups") if code is None and isinstance(found, dict) else None
    if not isinstance(groups, list):
        return None
    if not groups:
        return 0
    number = groups[0].get("id") if isinstance(groups[0], dict) else None
    return number if type(number) is int and 0 < number < 2**53 else None


def find(address: str, who: str, transport=None) -> dict:
    """{"url": ссылка или None, "problem": None, "bad_address", "not_group" или "unknown" (номер не узнали)}."""
    name = name_in(address)
    if name is None:
        return {"url": None, "problem": "bad_address"}
    if not _NUMBER.fullmatch(name):
        number = None
        if _SLOTS.acquire(blocking=False):  # занято: не ждем и попытку проекта не тратим
            try:
                number = _ask(name, transport) if _allowed(who) else None
            finally:
                _SLOTS.release()
        if not number:
            return {"url": None, "problem": "not_group" if number == 0 else "unknown"}
        name = "club%d" % number
    return {"url": PAGE % name, "problem": None}
