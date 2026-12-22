"""Яндекс Вебмастер: добавить сайт клиента и подтвердить права (Issue #113).

Порядок по документации Яндекса (форматы не проверены на живом аккаунте, docs/oauth-yandex.md):
1. POST /v4/user/{id}/hosts добавляет сайт, 409 HOST_ALREADY_ADDED означает «уже добавлен».
2. GET .../verification возвращает код подтверждения (`verification_uin`) и состояние.
3. Код размещается на сайте одним из способов: метатег, HTML-файл или TXT-запись DNS.
4. POST .../verification?verification_type=... запускает проверку; результат читается тем же GET.

Код на сайт кладет клиент по инструкции. Автоматически код кладется только через `Placer` (доступ к сайту): сейчас
доступа нет ни у одного адаптера (пароль приложения WordPress не дает править шаблон или корень сайта, блог на
поддомене еще не слит), поэтому `get_placer()` возвращает None. С согласия владельца код ставит настройка сайта
(`site_setup`, решение 1247): плагином WordPress или запросом в репозиторий. Нажатия ограничены по частоте (одно в
WEBMASTER_INTERVAL секунд на клиента, счетчик в базе; одно нажатие делает до четырех вызовов Яндекса).
Данных нет = NULL = «нет данных», не «не подтвержден».
"""
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import func, text, update
from sqlalchemy.orm import Session

from echo_api.models import Site, now
from echo_api.yandex_api import HOST_ID_RE, UIN_RE, host_of

WEBMASTER_INTERVAL = 10  # секунд между нажатиями у одного клиента (квоты Яндекса неизвестны)

# имена состояний кабинета; сырое значение Яндекса хранится в site.wm_state
STATE_VIEW = {
    "NONE": "not_started",
    "IN_PROGRESS": "checking",
    "VERIFIED": "verified",
    "VERIFICATION_FAILED": "failed",
    "INTERNAL_ERROR": "yandex_error",
}
# причины отказа из документации Яндекса; неизвестная причина остается кодом без текста
REASON_TEXT = {
    "META_TAG_NOT_FOUND": "Яндекс не нашел метатег на главной странице",
    "WRONG_HTML_PAGE_CONTENT": "Файл есть, но его содержимое не совпадает с кодом",
    "DNS_RECORD_NOT_FOUND": "Яндекс не нашел TXT-запись (DNS обновляется до суток)",
    "DELEGATION_CANCELLED": "Делегирование прав отменено",
}


class Placer(Protocol):
    """Доступ к сайту клиента: кладет код подтверждения без участия клиента. Возвращает True, если разместил."""

    methods: tuple[str, ...]

    def place(self, method: str, uin: str, site: Site) -> bool: ...


def get_placer() -> Placer | None:
    """Зависимость FastAPI. Пока ни один адаптер не умеет класть метатег или файл в корень (см. docstring модуля)."""
    return None


def instructions(uin: str, site_url: str) -> dict:
    """Готовый код для клиента, если автоматически положить нельзя. UIN проверен по UIN_RE: для HTML безопасен."""
    if not UIN_RE.fullmatch(uin):
        raise ValueError("uin")
    host = urlsplit(site_url).hostname or ""
    name = "yandex_%s.html" % uin
    return {
        "META_TAG": {
            "where": "в блок head главной страницы",
            "code": '<meta name="yandex-verification" content="%s" />' % uin,
        },
        "HTML_FILE": {
            "where": "в корень сайта",
            "file_name": name,
            "url": "%s/%s" % (site_url.rstrip("/"), name),
            "content": (
                "<html>\n    <head>\n"
                '        <meta http-equiv="Content-Type" content="text/html; charset=UTF-8">\n'
                "    </head>\n    <body>Verification: %s</body>\n</html>" % uin
            ),
        },
        "DNS": {
            "where": "TXT-запись домена %s" % host,
            "record_type": "TXT",
            "value": "yandex-verification: %s" % uin,
        },
    }


def origin_of(host_id: str | None) -> str | None:
    """Адрес сайта по идентификатору Вебмастера ("https:www.example.ru:443" -> "https://www.example.ru"). Код надо
    разместить именно там, где его проверяет Яндекс: сайт с www, http или поддомен отличается от адреса клиента."""
    if not host_id or not HOST_ID_RE.fullmatch(host_id):
        return None
    scheme, host, port = host_id.split(":")
    default = {"http": "80", "https": "443"}[scheme]
    return "%s://%s%s" % (scheme, host, "" if port == default else ":" + port)


def host_matches(site: Site) -> bool:
    """Сайт Вебмастера относится к адресу клиента (имя без www то же). Состояние чужого сайта за состояние сайта клиента
    выдавать нельзя: «подтвержден» про другой домен было бы ложным доказательством владения."""
    target = origin_of(site.webmaster_host_id)
    return target is not None and host_of(target) == host_of(site.url)


def view(site: Site | None) -> dict:
    """Что показывает кабинет. Состояния нет (wm_state пуст): state None, то есть «нет данных»."""
    if site is None:
        return {"site": None, "host_id": None, "host_url": None, "host_mismatch": False, "state": None,
                "method": None, "fail_reason": None, "fail_text": None, "checked_at": None, "instructions": None}
    target = origin_of(site.webmaster_host_id) or site.url
    mismatch = bool(site.webmaster_host_id) and not host_matches(site)
    state = STATE_VIEW.get(site.wm_state) if site.wm_state and not mismatch else None
    show = bool(site.wm_uin) and site.wm_state != "VERIFIED" and not mismatch
    return {
        "site": site.url,
        "host_id": site.webmaster_host_id,
        "host_url": origin_of(site.webmaster_host_id),
        "host_mismatch": mismatch,  # выбран сайт Вебмастера с другим именем: его состояние не показываем
        "state": state,
        "method": site.wm_method,
        "fail_reason": site.wm_fail_reason,
        "fail_text": REASON_TEXT.get(site.wm_fail_reason) if site.wm_fail_reason else None,
        "checked_at": site.wm_checked_at.isoformat() if site.wm_checked_at else None,
        "instructions": instructions(site.wm_uin, target) if show else None,
    }


def allow_call(db: Session, site: Site) -> bool:
    """Одно нажатие в WEBMASTER_INTERVAL секунд на клиента (условный UPDATE, верно для нескольких процессов)."""
    result = db.execute(
        update(Site)
        .where(
            Site.id == site.id,
            (Site.wm_last_call_at.is_(None))
            | (Site.wm_last_call_at < func.now() - text("interval '%d seconds'" % WEBMASTER_INTERVAL)),
        )
        .values(wm_last_call_at=func.now())
    )
    db.commit()
    return result.rowcount == 1


def store(db: Session, site: Site, url: str, expected_host: str | None, host_id: str, result: dict | None) -> bool:
    """Записать результат, только если адрес и выбранный сайт Вебмастера не сменились за время вызова
    (expected_host: что было записано до вызова). False: сменились, результат к новому выбору не относится."""
    values = {"webmaster_host_id": host_id, "updated_at": now()}
    if result is None and host_id != expected_host:  # другой сайт Вебмастера: прежнее состояние к нему не относится
        values.update(wm_state=None, wm_method=None, wm_uin=None, wm_fail_reason=None, wm_checked_at=None)
    if result is not None:
        values.update(
            wm_state=result["state"],
            wm_method=result["method"],
            wm_uin=result["uin"],
            wm_fail_reason=result["fail_reason"],
            wm_checked_at=func.now(),
        )
    done = db.execute(
        update(Site)
        .where(Site.id == site.id, Site.url == url, Site.webmaster_host_id.is_not_distinct_from(expected_host))
        .values(**values)
    )
    db.commit()
    db.refresh(site)
    return done.rowcount == 1


def note_unverified(db: Session, site: Site, items: list, before: tuple) -> None:
    """Свежий список сайтов Яндекса говорит, что права на выбранный сайт не подтверждены, а у нас записано «подтвержден»
    или ничего: записываем «не подтвержден», и все экраны, которые читают права, говорят то же, что список (#1206).
    Сайта в списке нет: ничего не утверждаем, список бывает обрезан. Идущую или отказавшую проверку не трогаем.
    before: (адрес, сайт Вебмастера, состояние, время проверки) до запроса к Яндексу. Сменилось: список старше."""
    url, host_id, state, checked = before
    if state not in (None, "VERIFIED") or not host_matches(site):
        return
    if not any(h["id"] == host_id and not h["verified"] for h in items):
        return
    db.execute(update(Site).where(
        Site.id == site.id, Site.url == url, Site.webmaster_host_id == host_id,
        Site.wm_state.is_not_distinct_from(state), Site.wm_checked_at.is_not_distinct_from(checked),
    ).values(wm_state="NONE", wm_fail_reason=None, wm_checked_at=func.now()))
    db.commit()
    db.refresh(site)


def snapshot(site: Site | None) -> tuple | None:
    """То, что `note_unverified` сверяет после ответа Яндекса."""
    return None if site is None else (site.url, site.webmaster_host_id, site.wm_state, site.wm_checked_at)


def reset(site: Site):
    """Сайт или выбранный сайт Вебмастера сменился: прежнее состояние подтверждения к новому не относится."""
    site.wm_state = site.wm_method = site.wm_uin = site.wm_fail_reason = site.wm_checked_at = None

