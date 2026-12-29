import json
import re
from urllib.parse import parse_qs, urlparse

from sqlalchemy import func, select

from echo_api import yandex_oauth as y

ORIGIN = "https://app.echo-ai.tech"
TOKEN = "SECRET-ACCESS-TOKEN-123"


class FakeGateway:
    def __init__(self):
        self.info = y.YandexUser("1001", "ivan", "Иван")
        self.exchanged = []
        self.fail = None

    scope = "login:info metrika:read webmaster:hostinfo"

    def exchange_code(self, code, required=y.LOGIN_SCOPES):
        self.exchanged.append(code)
        if self.fail:
            raise self.fail
        # как настоящий Яндекс OAuth (_token_call): scope приходит только при неполной выдаче, None = выдано все
        if self.scope is not None and not set(required) <= set(self.scope.split()):
            raise y.ScopesMissing("Выданы не все нужные права")
        return y.Tokens(TOKEN, "REFRESH-TOKEN-456", 9999999999, self.scope)

    def refresh(self, refresh_token):
        self.refreshed = getattr(self, "refreshed", 0) + 1
        return y.Tokens("NEW-ACCESS-TOKEN", "NEW-REFRESH-TOKEN", 9999999999, self.scope)

    def user_info(self, access_token):
        assert access_token in (TOKEN, "NEW-ACCESS-TOKEN")
        return self.info


def begin(web, offer=True):
    r = web.post("/auth/yandex/start", json={"consent": True, "offer": offer}, headers={"Origin": ORIGIN})
    assert r.status_code == 200, r.text
    return r.json()["url"]


def state_of(location):
    return parse_qs(urlparse(location).query)["state"][0]


def sign_in(web, code="code-1", offer=True):
    state = state_of(begin(web, offer))
    return web.get("/auth/yandex/callback", params={"code": code, "state": state})


def errors(r):
    return parse_qs(urlparse(r.headers["location"]).query).get("auth_error")


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))




def seal_baseline(db, client_id):
    """Запечатанный исходный срез клиента (Issue #377): все источники «недоступны». Публикатор без него не берет
    первую публикацию на сайт, поэтому тесты публикатора ставят его заранее."""
    from echo_api import site_baseline as sb
    from echo_api.models import Site, SiteBaseline, SiteBaselineItem, now

    site = db.scalar(select(Site).where(Site.client_id == client_id))
    row = SiteBaseline(client_id=client_id, site_url=sb.norm_url(site.url), control_reason="single_page_site")
    db.add(row)
    db.flush()
    for source in sb.REQUIRED_SOURCES:
        origin = sb.PROJECTION_ORIGIN[source]
        db.add(SiteBaselineItem(baseline_id=row.id, client_id=client_id, source=source, origin=origin,
                                status="unavailable", reason="site_new", subject="x", method="manual",
                                captured_at=now()))
    db.flush()
    row.sealed_at, row.sealed_role = now(), "admin"
    db.commit()
    return row.id


# Метки времени (доли секунды), uuid и длинные хеши в ответе дают случайные цифры. Проверка «числа клиента нет в
# ответе» подстрокой по всему тексту срабатывала на них сама (выкат 2a94689, PR 1015), поэтому ищем в остальном тексте.
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?")
_HASH = re.compile(r"\b[0-9a-fA-F]{32,}\b")


def stable_text(body) -> str:
    """Текст ответа (строка, JSON или структура) без меток времени, uuid и длинных хешей: остальное проверяется целиком,
    в том числе поля, которых в тесте не перечислено. Утечка числа клиента в любое такое поле остается видимой."""
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)
    for pattern in (_UUID, _STAMP, _HASH):
        text = pattern.sub("~", text)
    return text


def project_cookie(jar, base):
    """Имя единственной cookie подключения в браузере теста: у каждого проекта и ссылки своя (Issue #478)."""
    names = {c.name for c in jar.jar if re.fullmatch(re.escape(base) + "_[0-9a-f]{32}", c.name)}
    assert len(names) == 1, names
    return names.pop()
