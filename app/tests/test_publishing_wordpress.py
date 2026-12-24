"""Адаптер WordPress против поддельной площадки (Issue #108). Инварианты 1, 2, 3, 6 раздела «Публикация без дублей»
(тесты 4, 5, 7, 8 относятся к публикатору #95). Поддельный WordPress повторяет поведение, проверенное на живом WordPress 6.5."""
import base64
import hashlib
import hmac
import json
import logging
import ssl
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from echo_api.publishing import base, wordpress
from echo_api.publishing.base import ArticlePayload, NotSent, ReconcileError, Rejected, Unknown
from echo_api.publishing.wordpress import WordPressAdapter, WordPressCredentials

SITE = "https://client.example"
PASSWORD = "abcd EFGH 1234 ijkl MNOP 5678"
PUBLIC_IP = "93.184.216.34"
SECRET = b"S" * 32
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
LATE = {"attempt_started_at": NOW - timedelta(minutes=11), "now": NOW}  # сверка после паузы 10 минут
EMPTY_LIST = {"X-WP-TotalPages": "1", "X-WP-Total": "0"}
EDITOR_CAPS = {"edit_posts": True, "publish_posts": True, "edit_others_posts": True}


def tok(key):
    return hmac.new(SECRET, key.encode(), hashlib.sha256).hexdigest()[:24]


def mark(key):
    return "<!-- ref:%s -->" % tok(key)


def resolve_public(host, port):
    return [PUBLIC_IP]


class FakeWordPress:
    """Хранит записи, повторяет правила slug (-2) и корзины (`__trashed`), поиск по сырому содержимому."""

    def __init__(self):
        self.posts = []
        self.requests = []
        self.roots = []               # чтения корня /wp-json/ перед первой записью (без пароля), отдельно от запросов
        self.caps = dict(EDITOR_CAPS)
        self.lock = threading.Lock()
        self.fail_post = None         # None | 'timeout_after_accept' | 'timeout_before' | 'connect' | 'tls' | http-код
        self.fail_get = None          # None | 'connect' | http-код | 'html'
        self.expect_auth = ("echo-ai", PASSWORD)
        self.post_body = None         # заменить тело ответа POST
        self.strip_auth = False       # хостинг срезает заголовок Authorization
        self.sections = None          # {id: (название, slug, число записей, родитель)}; None: рубрик в REST API нет

    def add(self, slug, content="x", status="publish"):
        post = {"id": len(self.posts) + 10, "slug": slug, "status": status, "content": {"raw": content},
                "link": "%s/%s/" % (SITE, slug), "meta": {}, "author": 2}
        self.posts.append(post)
        return post

    def count(self, key):
        return sum(1 for p in self.posts if mark(key) in p["content"]["raw"])

    # --- обработчик httpx.MockTransport ---
    def __call__(self, request):
        if request.method == "GET" and request.url.path.endswith("/wp-json/"):
            assert "authorization" not in request.headers
            self.roots.append(request)
            return httpx.Response(200, json={"namespaces": ["wp/v2"]})
        self.requests.append(request)
        user, _, pw = base64.b64decode(request.headers.get("authorization", "Basic ")[6:]).decode().partition(":")
        if self.strip_auth or "authorization" not in request.headers:
            return httpx.Response(401, json={"code": "rest_not_logged_in"})
        if (user, pw) != self.expect_auth:
            return httpx.Response(401, json={"code": "incorrect_password"})
        path, q = request.url.path, dict(request.url.params)
        if request.method == "POST" and path.endswith("/posts"):
            return self._post(request)
        if self.fail_get == "connect":
            raise httpx.ConnectError("boom")
        if isinstance(self.fail_get, int):
            return httpx.Response(self.fail_get, json={"code": "x"})
        if self.fail_get == "html":
            return httpx.Response(200, text="<html>WAF</html>")
        if path.endswith("/users/me"):
            return httpx.Response(200, json={"id": 2, "capabilities": self.caps})
        if path.endswith("/posts"):
            return self._list(q)
        if "/categories" in path and self.sections is not None:
            return self._sections(path, q)
        return httpx.Response(404, json={"code": "rest_no_route"})

    def _sections(self, path, q):
        rows = [{"id": i, "name": n, "slug": s, "count": c, "parent": p} for i, (n, s, c, p) in self.sections.items()]
        if not path.endswith("/categories"):
            found = [r for r in rows if r["id"] == int(path.rsplit("/", 1)[1])]
            return httpx.Response(200, json=found[0]) if found else httpx.Response(404, json={"code": "rest_term_invalid"})
        rows.sort(key=lambda r: -r["count"])
        first = (int(q["page"]) - 1) * int(q["per_page"])
        return httpx.Response(200, json=rows[first:first + int(q["per_page"])])

    def _post(self, request):
        data = json.loads(request.content)
        if self.fail_post == "connect":
            raise httpx.ConnectError("refused")
        if self.fail_post == "tls_reset":
            err = httpx.ConnectError("reset")
            err.__cause__ = ssl.SSLEOFError("eof")
            raise err
        if self.fail_post == "tls":
            err = httpx.ConnectError("tls")
            err.__cause__ = ssl.SSLCertVerificationError("bad cert")
            raise err
        if self.fail_post == "timeout_before":
            raise httpx.ReadTimeout("slow")
        if isinstance(self.fail_post, int):
            return httpx.Response(self.fail_post, json={"code": "rest_cannot_create", "message": "secret " + PASSWORD},
                                  headers={"Retry-After": "7"})
        with self.lock:
            slug, n = data["slug"], 1
            while any(p["slug"] == slug and p["status"] != "trash" for p in self.posts):
                n += 1
                slug = "%s-%d" % (data["slug"], n)
            post = self.add(slug, data["content"], data["status"])
        if self.fail_post == "timeout_after_accept":
            raise httpx.ReadTimeout("пост принят, ответ не пришел")
        if self.post_body is not None:
            return httpx.Response(201, content=self.post_body)
        return httpx.Response(201, json=post)

    def _list(self, q):
        status, hits = q.get("status", "publish"), []
        for p in self.posts:
            if status == "any" and p["status"] == "trash":
                continue
            if status not in ("any", p["status"]):
                continue
            if "slug" in q and p["slug"] not in q["slug"].split(","):
                continue
            if "author" in q and str(p["author"]) != q["author"]:
                continue
            if "search" in q and q["search"] not in p["content"]["raw"]:
                continue
            hits.append(p)
        shown = [p for p in hits if not p.get("hidden")]  # как WordPress: пропускает молча, а в числе оставляет
        return httpx.Response(200, json=shown, headers={"X-WP-TotalPages": "1", "X-WP-Total": str(len(hits))})


def make(wp, **kw):
    creds = WordPressCredentials(SITE, "echo-ai", PASSWORD)
    return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(wp),
                            resolver=kw.pop("resolver", resolve_public), **kw)


def art(key="echo-1-1", slug="kak-vybrat-kuhnyu"):
    return ArticlePayload(key=key, slug=slug, title="Как выбрать кухню", html="<p>Текст</p>")


@pytest.fixture
def wp():
    return FakeWordPress()


# --- публикация -------------------------------------------------------------------------------------------------------

def test_publish_creates_one_post_with_key_in_body(wp):
    res = make(wp).publish(art())
    assert (res.external_id, res.remote_status) == ("10", "publish")
    assert res.url == SITE + "/kak-vybrat-kuhnyu/"
    sent = json.loads(wp.requests[0].content)
    assert sent["content"].startswith(mark("echo-1-1") + "\n<p>")
    assert "echo-1-1" not in sent["content"]  # номера клиента и статьи в публичный HTML не попадают
    assert sent["status"] == "publish" and "meta" not in sent  # мета-поле без register_meta WordPress молча теряет


def test_request_is_pinned_to_checked_ip_with_original_host_and_sni(wp):
    make(wp).publish(art())
    r = wp.requests[0]
    assert r.url.path == "/wp-json/wp/v2/posts" and len(wp.roots) == 1
    for sent in (r, wp.roots[0]):
        assert sent.url.host == PUBLIC_IP and sent.url.scheme == "https"
        assert sent.headers["host"] == "client.example"
        assert sent.extensions["sni_hostname"] == "client.example"


def test_basic_auth_uses_application_password_and_sends_user_agent(wp):
    make(wp).publish(art())
    assert wp.requests[0].headers["user-agent"].startswith("EchoAI-Publisher")


# --- инвариант 1: таймаут после приема поста = один пост -----------------------------------------------------------------

def test_timeout_after_accept_is_unknown_then_reconcile_finds_exactly_one_post(wp):
    wp.fail_post = "timeout_after_accept"
    ad = make(wp)
    with pytest.raises(Unknown):
        ad.publish(art())
    wp.fail_post = None
    res = ad.reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert res.outcome == base.FOUND and res.post.external_id == "10"
    assert wp.count("echo-1-1") == 1  # публикатор из unknown не вызывает publish() повторно, пост один


# --- инвариант 2: падение между вызовом и записью id -----------------------------------------------------------------------

class MiniPublisher:
    """Минимальная копия правил 1-3 спецификации (условный UPDATE, unknown после падения, только сверка). Настоящий публикатор: #95."""

    def __init__(self, adapter):
        self.adapter, self.status, self.external_id = adapter, "pending", None
        self.lock, self.calls = threading.Lock(), 0

    def claim(self):
        with self.lock:  # UPDATE ... WHERE status='pending'
            if self.status != "pending":
                return False
            self.status = "publishing"
            return True

    def run(self, article, crash_after_call=False):
        if not self.claim():
            return
        try:
            self.calls += 1
            res = self.adapter.publish(article)
            if crash_after_call:
                raise SystemExit("процесс убит до записи external_id")
            self.status, self.external_id = "published", res.external_id
        except Unknown:
            self.status = "unknown"
        except NotSent:
            self.status = "pending"
        except Rejected:
            self.status = "failed"

    def recover(self, article):
        if self.status == "publishing":  # нет heartbeat: unknown
            self.status = "unknown"
        if self.status == "unknown":
            r = self.adapter.reconcile(article.key, article.slug, **LATE)
            if r.outcome == base.FOUND:
                self.status, self.external_id = "published", r.post.external_id
            elif r.outcome == base.NOT_FOUND:
                self.status = "pending"


def test_crash_between_call_and_id_write_never_repeats_call_without_reconcile(wp):
    pub, a = MiniPublisher(make(wp)), art()
    with pytest.raises(SystemExit):
        pub.run(a, crash_after_call=True)
    assert pub.status == "publishing" and wp.count("echo-1-1") == 1
    pub.recover(a)
    assert (pub.status, pub.external_id) == ("published", "10")
    pub.run(a)  # публикатор снова пробует задачу: переход pending->publishing невозможен
    assert pub.calls == 1 and wp.count("echo-1-1") == 1


# --- инвариант 3: два публикатора = один пост -------------------------------------------------------------------------------

def test_two_publishers_create_one_post(wp):
    pub, a = MiniPublisher(make(wp)), art()
    threads = [threading.Thread(target=pub.run, args=(a,)) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert wp.count("echo-1-1") == 1 and pub.status == "published"


# --- инвариант 6: slug с суффиксом ------------------------------------------------------------------------------------------

def test_slug_suffix_post_with_our_key_is_found_not_duplicated(wp):
    wp.add("kak-vybrat-kuhnyu", "чужая страница клиента")
    wp.fail_post = "timeout_after_accept"
    ad = make(wp)
    with pytest.raises(Unknown):
        ad.publish(art())
    assert [p["slug"] for p in wp.posts] == ["kak-vybrat-kuhnyu", "kak-vybrat-kuhnyu-2"]
    res = ad.reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert res.outcome == base.FOUND and res.post.url.endswith("kak-vybrat-kuhnyu-2/")


def test_foreign_posts_with_slug_without_our_key_stay_ambiguous(wp):
    wp.add("kak-vybrat-kuhnyu", "чужая")
    assert make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE).outcome == base.AMBIGUOUS
    wp.posts.clear()
    wp.add("kak-vybrat-kuhnyu-2", "чужая")
    assert make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE).outcome == base.AMBIGUOUS


def test_nothing_found_allows_retry(wp):
    wp.add("drugaya-statya", "x")
    assert make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE).outcome == base.NOT_FOUND


def test_post_in_trash_is_found_and_reported_as_trash(wp):
    wp.add("kak-vybrat-kuhnyu__trashed", mark("echo-1-1") + "\nx", status="trash")
    res = make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert res.outcome == base.FOUND and res.post.remote_status == "trash"


def test_key_match_is_exact_not_substring(wp):
    wp.add("a", mark("echo-1-11") + "\nx")
    assert make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE).outcome == base.NOT_FOUND


def test_changed_slug_is_still_found_by_key(wp):
    wp.add("klient-pomenyal-slug", mark("echo-1-1") + "\nx")
    assert make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE).outcome == base.FOUND


def test_two_posts_with_our_key_are_ambiguous(wp):
    wp.add("a", mark("echo-1-1") + "\nx")
    wp.add("b", mark("echo-1-1") + "\ny")
    assert make(wp).reconcile("echo-1-1", "a", **LATE).outcome == base.AMBIGUOUS


# --- классификация исходов публикации -------------------------------------------------------------------------------------

@pytest.mark.parametrize("fail, exc", [("connect", NotSent), (429, NotSent), ("tls", Rejected), (400, Rejected),
                                       (401, Rejected), (403, Rejected), (404, Rejected), (302, Rejected),
                                       (500, Unknown), (502, Unknown), (504, Unknown), (408, Unknown),
                                       ("timeout_before", Unknown)])
def test_outcome_classes(wp, fail, exc):
    wp.fail_post = fail
    with pytest.raises(exc):
        make(wp).publish(art())
    assert wp.count("echo-1-1") == 0


def test_429_carries_retry_after(wp):
    wp.fail_post = 429
    with pytest.raises(NotSent) as e:
        make(wp).publish(art())
    assert e.value.retry_after == 7


@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"id": "x", "link": 1}', b'[1]'])
def test_success_with_unreadable_body_is_unknown_not_failed(wp, body):
    wp.post_body = body
    with pytest.raises(Unknown):
        make(wp).publish(art())


def test_oversized_response_is_unknown(wp):
    wp.post_body = b"x" * (5 * 1024 * 1024)
    with pytest.raises(Unknown):
        make(wp).publish(art())


def test_total_deadline_is_unknown(wp):
    wp.post_body = b'{"id":1,"link":"x"}'
    with pytest.raises(Unknown):  # время вышло, пока сайт отвечал на запись
        make(wp, clock=lambda: 200.0 if wp.requests else 0.0).publish(art())
    assert len(wp.requests) == 1


def test_dns_failure_is_not_sent(wp):
    def broken(host, port):
        raise OSError("no such host")
    with pytest.raises(NotSent):
        make(wp, resolver=broken).publish(art())
    assert wp.requests == []


# --- сверка не принимает «нет данных» за «нет поста» ---------------------------------------------------------------------

@pytest.mark.parametrize("fail", ["connect", 500, 403, 401, "html"])
def test_reconcile_failures_never_mean_not_found(wp, fail):
    wp.fail_get = fail
    with pytest.raises(ReconcileError):
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)


def test_reconcile_with_wrong_password_raises(wp):
    wp.expect_auth = ("echo-ai", "another")
    with pytest.raises(ReconcileError):
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)


def test_reconcile_requires_edit_others_posts(wp):
    wp.caps = {"edit_posts": True, "publish_posts": True}  # роль «Автор»: чужих записей не видит
    with pytest.raises(ReconcileError):
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)


def test_reconcile_rejects_bad_key_and_slug(wp):
    with pytest.raises(ValueError):
        make(wp).reconcile("echo-1 --> <script>", "a", **LATE)


# --- проверка доступа для кабинета -----------------------------------------------------------------------------------------

def test_check_access_editor_is_minimal(wp):
    r = make(wp).check_access()
    assert (r.ok, r.can_publish, r.can_reconcile, r.excessive_caps) == (True, True, True, ())


def test_check_access_flags_admin_rights(wp):
    wp.caps = dict(EDITOR_CAPS, manage_options=True, install_plugins=True, edit_users=True)
    r = make(wp).check_access()
    assert not r.ok and r.problem == "excessive_rights"  # пароль с правами администратора не принимаем
    assert set(r.excessive_caps) == {"manage_options", "install_plugins", "edit_users"}
    assert not r.can_publish and not r.can_reconcile


@pytest.mark.parametrize("setup, problem", [
    (lambda w: setattr(w, "expect_auth", ("x", "y")), "credentials"),
    (lambda w: setattr(w, "strip_auth", True), "not_logged_in"),
    (lambda w: setattr(w, "fail_get", 403), "forbidden"),
    (lambda w: setattr(w, "fail_get", 404), "rest_disabled"),
    (lambda w: setattr(w, "fail_get", 301), "redirect"),
    (lambda w: setattr(w, "fail_get", "connect"), "network"),
    (lambda w: setattr(w, "fail_get", "html"), "unexpected"),
])
def test_check_access_problem_codes(wp, setup, problem):
    setup(wp)
    r = make(wp).check_access()
    assert (r.ok, r.problem) == (False, problem)


# --- адрес сайта: клиент вводит его сам -----------------------------------------------------------------------------------

@pytest.mark.parametrize("addr", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "fd00::1",
                                  "::ffff:127.0.0.1", "100.64.0.1", "0.0.0.0"])
def test_internal_addresses_are_blocked_before_any_request(wp, addr):
    ad = make(wp, resolver=lambda h, p: [addr])
    with pytest.raises(Rejected):
        ad.publish(art())
    assert ad.check_access().problem == "url"
    with pytest.raises(ReconcileError):
        ad.reconcile("echo-1-1", "a", **LATE)
    assert wp.requests == []


def test_one_internal_address_among_public_blocks_all(wp):
    with pytest.raises(Rejected):
        make(wp, resolver=lambda h, p: [PUBLIC_IP, "10.0.0.1"]).publish(art())
    assert wp.requests == []


@pytest.mark.parametrize("url", ["http://client.example", "https://127.0.0.1", "https://[::1]", "https://client.example:8443",
                                 "https://user:pw@client.example", "https://client.example/?x=1", "ftp://client.example", ""])
def test_bad_site_urls_are_refused(url):
    with pytest.raises(ValueError):
        WordPressAdapter(WordPressCredentials(url, "u", "p"), marker_secret=SECRET)


def test_site_in_subdirectory_keeps_path(wp):
    creds = WordPressCredentials("https://client.example/blog/", "echo-ai", PASSWORD)
    WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(wp), resolver=resolve_public).publish(art())
    assert wp.requests[0].url.path == "/blog/wp-json/wp/v2/posts"


def test_redirect_is_not_followed_and_password_not_sent_elsewhere():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})
    ad = WordPressAdapter(WordPressCredentials(SITE, "echo-ai", PASSWORD), marker_secret=SECRET,
                          transport=httpx.MockTransport(handler), resolver=resolve_public)
    with pytest.raises(Rejected):
        ad.publish(art())
    assert [r.method for r in seen] == ["GET", "POST"] and {r.url.host for r in seen} == {PUBLIC_IP}
    assert "authorization" not in seen[0].headers


def test_idn_domain_is_punycoded(wp):
    seen = []

    def resolver(host, port):
        seen.append(host)
        return [PUBLIC_IP]
    creds = WordPressCredentials("https://кухни-москвы.рф", "echo-ai", PASSWORD)
    WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(wp), resolver=resolver).publish(art())
    assert seen == ["xn----ctbwbbbxbl5o.xn--p1ai"] or seen[0].startswith("xn--")
    assert wp.requests[0].headers["host"] == seen[0]


# --- секреты ----------------------------------------------------------------------------------------------------------------

def test_password_never_in_repr_errors_or_logs(wp, caplog):
    caplog.set_level(logging.DEBUG)
    creds = WordPressCredentials(SITE, "echo-ai", PASSWORD)
    assert PASSWORD not in repr(creds) and PASSWORD not in str(creds) and "MNOP" not in repr(creds)
    wp.fail_post = 403  # тело ответа площадки содержит пароль: в ошибку попадает только код
    with pytest.raises(Rejected) as e:
        make(wp).publish(art())
    assert PASSWORD not in str(e.value) and "secret" not in str(e.value) and "rest_cannot_create" in str(e.value)
    assert PASSWORD not in caplog.text and "MNOP" not in caplog.text


# --- данные статьи ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kw", [{"key": "echo-1 --> <script>"}, {"key": "x-1-1"}, {"slug": "Kuhnya"}, {"slug": "a b"},
                                {"slug": "a--b"}, {"title": " "}, {"html": ""}, {"slug": "x" * 151}])
def test_article_payload_validation(kw):
    args = dict(key="echo-1-1", slug="a", title="t", html="<p>x</p>")
    with pytest.raises(ValueError):
        ArticlePayload(**dict(args, **kw))


# --- правки по ревью ------------------------------------------------------------------------------------------------------

def test_key_found_by_slug_when_site_search_misses_it(wp):
    """Плагин поиска может вернуть пусто на search=...: запись с нашим ключом все равно находится по slug."""
    wp.add("kak-vybrat-kuhnyu-2", mark("echo-1-1") + "\nx")
    orig = wp._list
    wp._list = lambda q: httpx.Response(200, json=[], headers=EMPTY_LIST) if "search" in q else orig(q)
    res = make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert res.outcome == base.FOUND and res.post.external_id == "10"


def test_missing_total_pages_header_is_reconcile_error_not_not_found(wp):
    orig = wp._list
    wp._list = lambda q: httpx.Response(200, json=orig(q).json())  # CDN убрал X-WP-TotalPages
    with pytest.raises(ReconcileError):
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    wp._list = lambda q: httpx.Response(200, json=orig(q).json(), headers={"X-WP-TotalPages": "1"})  # нет X-WP-Total
    with pytest.raises(ReconcileError):
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)


@pytest.mark.parametrize("slug,text,status", [("drugoe-imya", mark("echo-1-1"), "draft"),
                                              ("drugoe-imya", mark("echo-1-1"), "trash"),
                                              ("kak-vybrat-kuhnyu", "чужая", "private")])
def test_post_we_may_not_see_is_never_not_found(wp, slug, text, status):
    """Право из отметки плагина чужих черновиков и личных записей не открывает (Issue #1590): нашу статью могли
    передать другому автору и скрыть. «Не найдено» здесь выпустило бы ее второй раз."""
    wp.add(slug, text, status)["hidden"] = True
    with pytest.raises(ReconcileError, match="не видно"):
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)


def test_token_depends_on_secret_and_marker_secret_is_required(wp):
    creds = WordPressCredentials(SITE, "echo-ai", PASSWORD)
    for bad in (None, b"short", "x" * 40):
        with pytest.raises(ValueError):
            WordPressAdapter(creds, marker_secret=bad)
    make(wp).publish(art())
    other = WordPressAdapter(creds, marker_secret=b"T" * 32, transport=httpx.MockTransport(wp), resolver=resolve_public)
    assert other.reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE).outcome == base.AMBIGUOUS  # чужой секрет: свой пост не опознан


def test_only_certificate_errors_are_permanent(wp):
    wp.fail_post = "tls_reset"
    with pytest.raises(NotSent):
        make(wp).publish(art())


def test_second_address_is_tried_when_first_refuses(wp):
    orig, calls = wp.__call__, []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "93.184.216.35":
            raise httpx.ConnectError("refused")
        return orig(request)
    creds = WordPressCredentials(SITE, "echo-ai", PASSWORD)
    ad = WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(handler),
                          resolver=lambda h, p: ["93.184.216.35", PUBLIC_IP])
    assert ad.publish(art()).external_id == "10"
    assert calls == ["93.184.216.35", PUBLIC_IP] * 2  # чтение корня и сама запись


def test_environment_proxy_is_ignored(wp, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    assert make(wp).publish(art()).external_id == "10"


# --- вторая проверка (PR 122) -----------------------------------------------------------------------------------------------

def test_reconcile_too_early_after_connection_loss_then_late_post_gives_one_post(wp):
    """B1: после обрыва PHP на сайте еще дописывает пост. Ранняя сверка отказывает, поздняя находит ровно один пост."""
    ad = make(wp)
    started = NOW
    wp.fail_post = "timeout_before"  # ответ не пришел, пост пока не создан
    with pytest.raises(Unknown):
        ad.publish(art())
    for minutes in (0, 1, 9):
        with pytest.raises(base.ReconcileTooEarly):
            ad.reconcile("echo-1-1", "kak-vybrat-kuhnyu", attempt_started_at=started, now=started + timedelta(minutes=minutes))
    assert wp.requests[-1].method == "POST"  # ранняя сверка не сделала ни одного запроса
    wp.add("kak-vybrat-kuhnyu", mark("echo-1-1") + "\nx")  # PHP дописал пост
    res = ad.reconcile("echo-1-1", "kak-vybrat-kuhnyu", attempt_started_at=started, now=started + timedelta(minutes=10))
    assert res.outcome == base.FOUND and wp.count("echo-1-1") == 1


def test_too_early_is_a_reconcile_error_and_none_is_refused_clearly(wp):
    assert issubclass(base.ReconcileTooEarly, ReconcileError)
    with pytest.raises(ValueError):
        make(wp).reconcile("echo-1-1", "a", attempt_started_at=None, now=NOW)


def test_attempt_started_at_must_be_timezone_aware(wp):
    with pytest.raises(ValueError):
        make(wp).reconcile("echo-1-1", "a", attempt_started_at=datetime(2026, 1, 1), now=NOW)


def test_fallback_by_author_finds_trashed_post_with_changed_slug_when_search_is_broken(wp):
    """5: плагин поиска вырезал комментарии из индекса, клиент сменил slug и удалил пост: находим по автору и корзине."""
    wp.add("klient-pomenyal__trashed", mark("echo-1-1") + "\nx", status="trash")
    orig = wp._list
    wp._list = lambda q: httpx.Response(200, json=[], headers=EMPTY_LIST) if "search" in q else orig(q)
    res = make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert res.outcome == base.FOUND and res.post.remote_status == "trash"


def test_exceptions_do_not_carry_request_with_password(wp):
    """3: в цепочке исключений нет httpx-объектов с заголовком Authorization."""
    def chain(exc):
        seen = []
        while exc is not None and len(seen) < 10:
            seen.append(exc)
            exc = exc.__cause__ or exc.__context__
        return seen
    wp.fail_post = "timeout_before"
    with pytest.raises(Unknown) as e:
        make(wp).publish(art())
    assert chain(e.value) == [e.value]
    wp.fail_get = "connect"
    with pytest.raises(ReconcileError) as e:
        make(wp).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert chain(e.value) == [e.value]
    wp.fail_post = "tls"
    with pytest.raises(Rejected) as e:
        make(wp).publish(art())
    assert chain(e.value) == [e.value]


@pytest.mark.parametrize("addr", ["64:ff9b::7f00:1", "64:ff9b::a00:1", "::7f00:1", "fec0::1", "::", "2002:7f00:1::1",
                                  "2002:0a00:0001::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "fe80::1", "ff02::1",
                                  "::ffff:10.0.0.1", "not-an-ip"])
def test_ipv6_corner_cases_are_blocked(wp, addr):
    with pytest.raises(Rejected):
        make(wp, resolver=lambda h, p: [addr]).publish(art())
    assert wp.requests == []


@pytest.mark.parametrize("addr", ["2606:2800:220:1:248:1893:25c8:1946", "2002:5db8:d822::1", "93.184.216.34"])
def test_public_addresses_pass(wp, addr):
    assert make(wp, resolver=lambda h, p: [addr]).publish(art()).external_id == "10"


def test_reconcile_has_total_deadline(wp):
    ticks = iter([0, 1] + [500] * 50)  # старт, первый запрос, дальше срок вышел
    with pytest.raises(ReconcileError):
        make(wp, clock=lambda: next(ticks)).reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert len(wp.requests) <= 2


@pytest.mark.parametrize("fail", [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")])
def test_broken_root_does_not_stop_the_write(wp, fail):
    """Корень не ответил: вид адреса неизвестен, запись идет по /wp-json/ один раз."""
    def site(request):
        if request.method == "GET":
            raise fail
        return wp(request)

    with make(site) as a:
        assert a.publish(art()).external_id == "10"
    assert len(wp.requests) == 1 and wp.requests[0].url.path == "/wp-json/wp/v2/posts"


def test_unknown_address_kind_is_asked_again():
    """Корень один раз ответил отказом: вид адреса не запомнен как обычный, следующее чтение узнает его."""
    roots = []

    def site(request):
        route = request.url.params.get("rest_route")
        if route == "/":
            return httpx.Response(200, json={"namespaces": ["wp/v2"]})
        if route is not None:
            return httpx.Response(200, json={"id": 2, "capabilities": {}})
        if request.url.path == "/wp-json/":
            roots.append(request)
            if len(roots) == 1:
                return httpx.Response(429)
        return httpx.Response(404, text="<html>страница</html>")

    with make(site) as a:
        assert a._request("GET", "/users/me")[0] == 404
        assert a._request("GET", "/users/me")[0] == 200


def test_hanging_root_leaves_time_for_the_write(wp):
    """Корень висит до конца отведенного: у записи остается свой срок."""
    now, waits = [0.0], []

    def site(request):
        waits.append(request.extensions["timeout"]["read"])
        if request.method == "GET":
            now[0] += request.extensions["timeout"]["read"]
            raise httpx.ReadTimeout("slow")
        return wp(request)

    with make(site, clock=lambda: now[0]) as a:
        assert a.publish(art()).external_id == "10"
    assert waits == [20.0, 60.0]


def test_marker_name_is_neutral(wp):
    make(wp).publish(art())
    sent = json.loads(wp.requests[0].content)["content"]
    assert sent.startswith("<!-- ref:") and "echo" not in sent.lower().split("-->")[0]


# --- предел ответа до того, как он занимает память (A2-01, Issue #615) ---------------------------------------------------

class _Chunks(httpx.SyncByteStream):
    """Ответ кусками, как из сети (httpx.Response(content=...) разбирает тело сразу и память не показывает)."""

    def __init__(self, data, size=65536, endless=None):
        self.data, self.size, self.endless, self.sent = data, size, endless, 0

    def __iter__(self):
        pos = 0
        while pos < len(self.data):
            self.sent += 1
            yield self.data[pos:pos + self.size]
            pos += self.size
        while self.endless:
            self.sent += 1
            yield self.endless


def streamed(wp_handler_status=200, stream=None, headers=None):
    return lambda request: httpx.Response(wp_handler_status, headers=headers or {}, stream=stream)


def adapter(handler):
    creds = WordPressCredentials(SITE, "echo-ai", PASSWORD)
    return WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(handler), resolver=resolve_public)


def test_client_asks_for_identity_encoding(wp):
    make(wp).check_access()
    assert wp.requests[0].headers["accept-encoding"] == "identity"


def test_gzip_bomb_is_rejected_without_memory_growth():
    import gzip
    import tracemalloc
    bomb = gzip.compress(b"[" + b" " * (120 * 1024 * 1024) + b"]", 9)  # 120 МиБ после распаковки, около 120 КиБ сжатого
    assert len(bomb) < 512 * 1024
    a = adapter(streamed(stream=_Chunks(bomb), headers={"content-encoding": "gzip"}))
    tracemalloc.start()
    try:
        report = a.check_access()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert report.ok is False and report.problem == "network"
    assert peak < 8 * 1024 * 1024, peak  # до исправления около 140 МиБ


@pytest.mark.parametrize("levels", [2, 3])
def test_stacked_content_encoding_is_not_unpacked_at_all(levels):
    """Аудит A2-01: `Content-Encoding: gzip, gzip` httpx раскрывает за один вызов; сотни байт давали сотни МиБ."""
    import gzip
    import tracemalloc
    bomb = gzip.compress(b"[" + b" " * (200 * 1024 * 1024) + b"]", 9)
    for _ in range(levels - 1):
        bomb = gzip.compress(bomb, 9)
    assert len(bomb) < 2048
    a = adapter(streamed(stream=_Chunks(bomb), headers={"content-encoding": ", ".join(["gzip"] * levels)}))
    tracemalloc.start()
    try:
        report = a.check_access()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert report.problem == "network" and peak < 4 * 1024 * 1024, peak  # до исправления около 600 МиБ


def test_bomb_in_publish_answer_is_unknown_not_a_crash():
    import gzip
    bomb = gzip.compress(b"x" * (50 * 1024 * 1024), 9)
    a = adapter(streamed(201, stream=_Chunks(bomb), headers={"content-encoding": "gzip"}))
    with pytest.raises(Unknown):
        a.publish(art())


class _NoRead(httpx.SyncByteStream):
    """Поток, который нельзя читать: любое чтение тела роняет тест (в отличие от присваивания __iter__ экземпляру,
    которое на dunder-метод класса не влияет)."""

    def __iter__(self):
        raise AssertionError("тело читать нельзя")


def test_declared_length_over_limit_is_refused_before_reading():
    a = adapter(lambda request: httpx.Response(200, headers={"content-length": str(5 * 1024 * 1024)},
                                               stream=_NoRead()))
    with pytest.raises(Unknown) as info:
        a.publish(art())
    assert "AssertionError" not in str(info.value)  # отказ по заявленной длине, чтение не начиналось


def test_declared_length_check_is_not_vacuous():
    """Страховка к тесту выше: поток с допустимой длиной читается, и ошибка чтения видна в тексте отказа."""
    a = adapter(lambda request: httpx.Response(200, headers={"content-length": "10"}, stream=_NoRead()))
    with pytest.raises(Unknown) as info:
        a.publish(art())
    assert "AssertionError" in str(info.value)


def test_endless_answer_stops_at_the_limit():
    stream = _Chunks(b"", endless=b"y" * 65536)
    endless = streamed(201, stream=stream)
    a = adapter(lambda r: endless(r) if r.method == "POST" else httpx.Response(403))
    with pytest.raises(Unknown):
        a.publish(art())
    assert stream.sent <= 4 * 1024 * 1024 // 65536 + 2  # прочитано не больше предела и одного куска


def test_users_me_has_a_smaller_limit_than_post_lists(wp):
    big = {"id": 2, "capabilities": {"edit_posts": True}, "pad": "x" * (2 * 1024 * 1024)}
    a = adapter(lambda request: httpx.Response(200, json=big))
    assert a.check_access().problem == "network"  # 2 МиБ: для списков записей допустимо, для «кто я» нет
    ok = {"id": 2, "capabilities": {"edit_posts": True, "publish_posts": True}, "pad": "x" * 1000}
    assert adapter(lambda request: httpx.Response(200, json=ok)).check_access().ok is True


@pytest.mark.parametrize("kind", ["gzip", "deflate", "deflate-raw"])
def test_small_compressed_answer_from_a_stubborn_site_is_still_read(kind):
    import gzip
    import zlib
    payload = json.dumps({"id": 2, "capabilities": EDITOR_CAPS}).encode()
    packed = {"gzip": gzip.compress(payload), "deflate": zlib.compress(payload),
              "deflate-raw": zlib.compress(payload)[2:-4]}[kind]
    enc = "gzip" if kind == "gzip" else "deflate"
    a = adapter(streamed(stream=_Chunks(packed, size=7), headers={"content-encoding": enc}))
    assert a.check_access().ok is True


def test_unsupported_content_encoding_is_not_decoded_blindly():
    a = adapter(streamed(stream=_Chunks(b"\x00" * 10), headers={"content-encoding": "br"}))
    assert a.check_access().problem == "network"


def test_corrupt_gzip_is_a_failed_read_not_a_crash():
    a = adapter(streamed(stream=_Chunks(b"not gzip at all"), headers={"content-encoding": "gzip"}))
    assert a.check_access().problem == "network"


def test_deeply_nested_json_is_not_json_not_a_recursion_crash(wp):
    deep = b"[" * 200000
    a = adapter(lambda request: httpx.Response(200, content=deep))
    assert a.check_access().problem == "unexpected"
    with pytest.raises(ReconcileError):
        a.reconcile("echo-1-1", "kak-vybrat-kuhnyu", **LATE)
    assert adapter(lambda request: httpx.Response(201, content=deep)).introspect()[0] == "unknown"


def test_answer_exactly_at_the_limit_passes():
    from echo_api.publishing import wordpress as w
    body = b'{"id": 1, "link": "https://client.example/x/", "pad": "%s"}' % (b"a" * 100)
    a = adapter(lambda request: httpx.Response(201, content=body))
    assert a.publish(art()).url == "https://client.example/x/"
    assert w.MAX_BODY == 4 * 1024 * 1024


# ---------- простые постоянные ссылки: REST API по /?rest_route= (отчет #1206) ----------

class PlainSite(FakeWordPress):
    """WordPress с простыми постоянными ссылками: по /wp-json/ отвечает страница темы, REST API по /?rest_route=."""

    def __init__(self, page=404, base=""):
        super().__init__()
        self.page, self.base, self.seen, self.values = page, base, [], {k: "" for k in wordpress.CONNECT_KEYS}
        self.pretty_root = None

    def __call__(self, request):
        route = request.url.params.get("rest_route")
        self.seen.append((request.method, request.url.path, route))
        assert request.url.path.startswith(self.base + "/")
        if route is None:
            if self.pretty_root and request.url.path == self.base + "/wp-json/":
                return self.pretty_root
            return httpx.Response(self.page, text="<html>Тема</html>")
        assert request.url.path == self.base + "/"
        if route == "/":
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"namespaces": ["wp/v2"], "routes": {}})
        if route == wordpress.CONNECT_API[len("/wp-json"):] + wordpress.CONNECT_ROUTE:
            if request.method == "POST":
                self.values = json.loads(request.content)["values"]
            return httpx.Response(200, json={"plugin": "echo-ai-connect", "can_write": True, "values": self.values})
        params = {k: v for k, v in request.url.params.items() if k != "rest_route"}
        inner = httpx.Request(request.method, request.url.copy_with(path="/wp-json" + route, params=params),
                              headers=request.headers, content=request.content)
        return super().__call__(inner)


@pytest.mark.parametrize("page", [404, 200])
@pytest.mark.parametrize("base", ["", "/blog"])
def test_plain_permalinks_work_on_the_whole_way(page, base):
    fake = PlainSite(page, base)
    creds = WordPressCredentials(SITE + base, "echo-ai", PASSWORD)
    with WordPressAdapter(creds, marker_secret=SECRET, transport=httpx.MockTransport(fake),
                             resolver=resolve_public) as a:
        assert a.check_access().ok
        state = a.connect_state()
        want = {**state["values"], "metrika_id": "555001"}
        assert a.connect_write(state["values"], want)["values"] == want and fake.values == want
    writes = [s for s in fake.seen if s[0] == "POST"]
    assert len(writes) == 1 and len([s for s in fake.seen if s[2] == "/"]) == 1  # вид адреса узнаем один раз


@pytest.mark.parametrize("page", [404, 200])
def test_first_write_on_plain_permalinks_is_done_once(page):
    fake = PlainSite(page)
    with make(fake) as a:
        a.publish(art())
    assert len(fake.posts) == 1


@pytest.mark.parametrize("root", [
    httpx.Response(200, json={"namespaces": ["wp/v2"]}), httpx.Response(401, json={"code": "rest_not_logged_in"}),
    httpx.Response(403, text="<html>"), httpx.Response(429), httpx.Response(503, text="<html>"),
    httpx.Response(404, json={"code": "rest_no_route"}), httpx.Response(200, json=[]), None])
def test_page_instead_of_an_answer_is_not_a_reason_to_write_again(root):
    """На запись ответила страница, а корень /wp-json/ отвечает или закрыт: запись могла пройти, не повторяем."""
    fake = PlainSite(200)
    fake.pretty_root = root
    with make(fake) as a:
        if root is None:
            a.publish(art())
        else:
            with pytest.raises(Unknown):
                a.publish(art())
    # корень тоже страница (None): вид известен до записи, она одна и сразу по нужному адресу
    assert [s[2] for s in fake.seen if s[0] == "POST"] == [None if root else "/wp/v2/posts"]


@pytest.mark.parametrize("closed", [404, 200, 403, 503])
@pytest.mark.parametrize("body", ["<b>Warning</b>: x {json}", "<b>Warning</b>: x"])
def test_write_with_a_warning_before_the_answer_is_not_repeated(closed, body):
    """Приемка 1403, Б1: запись создана, ответ испорчен, а корень /wp-json/ закрыт на веб-сервере."""
    fake, writes = FakeWordPress(), []

    def site(request):
        route = request.url.params.get("rest_route")
        if route == "/":
            return httpx.Response(200, json={"namespaces": ["wp/v2"]})
        if route is None and request.url.path == "/wp-json/":
            return httpx.Response(closed, text="<html>закрыто</html>")
        if route is not None:
            request = httpx.Request(request.method, "https://client.example/wp-json" + route, headers=request.headers,
                                    content=request.content)
        answer = fake(request)
        if request.method != "POST":
            return answer
        writes.append(request)
        return httpx.Response(200, text=body.replace("{json}", answer.text))

    with make(site) as a, pytest.raises(Unknown):
        a.publish(art())
    assert len(writes) == 1 and len(fake.posts) == 1
