"""Роботы нейросетей на блогах клиентов (Issue #611, docs/AI-BOTS.md): разбор журнала Caddy, проверка адреса, агрегаты,
служба (запись в базу без адресов), срок хранения и вид в кабинете. Сеть и DNS не вызываются."""
import json
import os
import pathlib
import re
import socket
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_strategy_api import client_of

from echo_api import ai_bots, ai_bots_service, audit_retention
from echo_api.database import session_factory
from echo_api.models import AiBotCollector, AiBotVisit, Client, ClientBlog, now

H = {"Origin": ORIGIN}
ROOT = pathlib.Path(__file__).resolve().parents[2]
GPT_IP = "203.0.113.7"  # «опубликованный» диапазон GPTBot в тестах: 203.0.113.0/24
FAKE_IP = "198.51.100.9"
TS = datetime(2026, 12, 16, 21, 30, tzinfo=UTC).timestamp()  # 00:30 17.12 по Москве


def entry(ua="Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot)", *, ip=GPT_IP,
          host="blog.shop.ru", uri="/statya?utm_source=x", status=200, method="GET", headers=None, logger=None,
          proxy=False):
    """Запись как ее шлет боевой Caddyfile: заголовков нет, строка агента в ua, признак посредника в proxy.
    headers: старый формат с заголовками (его служба тоже понимает)."""
    req = {"remote_ip": ip, "client_ip": ip, "proto": "HTTP/2.0", "method": method, "host": host, "uri": uri}
    e = {"level": "info", "ts": TS, "logger": logger or "http.log.access.log0", "msg": "handled request",
         "request": req, "status": status, "size": 100}
    if headers is None:
        e["ua"] = ua
        e.update({ai_bots.proxy_field(h): ("1" if proxy and h == "via" else "") for h in ai_bots.PROXY_HEADERS})
    else:
        req["headers"] = {"User-Agent": [ua], "Accept": ["*/*"], **headers}
    return json.dumps(e).encode()


def ranges(**sources):
    r = ai_bots.Ranges()
    for key, nets in sources.items():
        r.nets[key] = ai_bots.parse_ranges(json.dumps({"prefixes": [{"ipv4Prefix": n} for n in nets]}).encode())
        r.loaded_at[key] = TS
    return r


# --- перечень и выражение Caddy -----------------------------------------------------------------------------------

@pytest.mark.parametrize("ua,family", [
    ("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ChatGPT-User/1.0; +https://openai.com/bot)",
     "ChatGPT-User"),
    ("Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)", "OAI-SearchBot"),
    ("Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot)", "GPTBot"),
    ("Mozilla/5.0 (compatible; Claude-SearchBot/1.0; +Claude-SearchBot@anthropic.com)", "Claude-SearchBot"),
    ("Mozilla/5.0 (compatible; Claude-User/1.0; +Claude-User@anthropic.com)", "Claude-User"),
    ("Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)", "ClaudeBot"),
    ("Mozilla/5.0 (compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)", "PerplexityBot"),
    ("Mozilla/5.0 (compatible; Perplexity-User/1.0; +https://perplexity.ai/perplexity-user)", "Perplexity-User"),
    ("Mozilla/5.0 (compatible; YandexBot/3.0; +http://yandex.com/bots)", "YandexBot"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 8_1 like Mac OS X) (compatible; YandexMobileBot/3.0)", "YandexBot"),
    ("Mozilla/5.0 (compatible; YandexAdditional/3.0; +http://yandex.com/bots)", "YandexAdditional"),
    ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", "Googlebot"),
    ("Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", "Bingbot"),
    ("CCBot/2.0 (https://commoncrawl.org/faq/)", "CCBot"),
    ("meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)", "Meta-ExternalAgent"),
])
def test_classify_known_robots(ua, family):
    bot = ai_bots.classify(ua)
    assert bot is not None and bot.family == family
    assert re.search(ai_bots.caddy_ua_regex(), ua)  # Caddy пропускает его в журнал


@pytest.mark.parametrize("ua", [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 YaBrowser/24.12 Mobile",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 YandexSearch/90.0 Mobile Safari",
    "",
])
def test_people_are_not_robots_and_caddy_skips_them(ua):
    assert ai_bots.classify(ua) is None
    assert not re.search(ai_bots.caddy_ua_regex(), ua)


def test_caddyfile_regex_matches_catalog():
    """Выражение в ops/Caddyfile совпадает с перечнем: новый робот в коде без правки Caddyfile не считался бы молча."""
    caddyfile = (ROOT / "ops" / "Caddyfile").read_text()
    found = re.findall(r"^\s*@not_ai_bot not header_regexp User-Agent (\S+)\s*$", caddyfile, re.M)
    assert found == [ai_bots.caddy_ua_regex()]
    assert re.search(r"^\s*log_skip @not_ai_bot\s*$", caddyfile, re.M)
    assert "output net udp/127.0.0.1:9124" in caddyfile
    # признаки посредника в Caddyfile совпадают с PROXY_HEADERS, и у каждого фильтр «есть или нет»
    pairs = re.findall(r"^\s*log_append (px_\w+) \{http\.request\.header\.([A-Za-z-]+)\}\s*$", caddyfile, re.M)
    assert sorted(h.lower() for _, h in pairs) == sorted(ai_bots.PROXY_HEADERS)
    for field, header in pairs:
        assert field == ai_bots.proxy_field(header.lower())
        assert re.search(r'^\s*%s regexp "\^\[\\s\\S\]\+\$" "1"\s*$' % field, caddyfile, re.M), field
    # длинная строка агента не пишется (иначе запись не влезет в датаграмму и уйдет в stderr Caddy)
    assert re.search(r"^\s*@long_ua header_regexp User-Agent \^\.\{513\}\s*$", caddyfile, re.M)
    assert re.search(r"^\s*log_skip @long_ua\s*$", caddyfile, re.M)


def test_service_takes_socket_from_systemd(monkeypatch):
    """Адрес держит echo-ai-bots.socket: служба берет готовый дескриптор (LISTEN_FDS), а не занимает адрес сама."""
    held = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    held.bind(("127.0.0.1", 0))
    addr = held.getsockname()
    monkeypatch.setattr(ai_bots_service, "SD_LISTEN_FDS_START", held.detach())
    monkeypatch.setenv("LISTEN_PID", str(os.getpid()))
    monkeypatch.setenv("LISTEN_FDS", "1")
    monkeypatch.setenv("ECHO_AI_BOTS_LISTEN", "127.0.0.1:1")  # не используется: дескриптор от systemd важнее
    got = ai_bots_service.open_socket()
    try:
        assert got.getsockname() == addr and got.type == socket.SOCK_DGRAM
        assert "LISTEN_FDS" not in os.environ  # дочерние процессы дескриптор не наследуют по ошибке
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender.sendto(b"x", addr)
        sender.close()
        got.settimeout(2)
        assert got.recvfrom(10)[0] == b"x"
    finally:
        got.close()


def test_service_binds_itself_without_systemd(monkeypatch):
    monkeypatch.delenv("LISTEN_PID", raising=False)
    monkeypatch.delenv("LISTEN_FDS", raising=False)
    monkeypatch.setenv("ECHO_AI_BOTS_LISTEN", "127.0.0.1:0")
    got = ai_bots_service.open_socket()
    try:
        assert got.getsockname()[0] == "127.0.0.1"
    finally:
        got.close()


def test_service_unit_is_installable():
    """Без [Install] systemctl enable ничего не делает: после перезагрузки служба не поднялась бы (приемка PR 684)."""
    unit = (ROOT / "ops" / "systemd" / "echo-ai-bots.service").read_text()
    assert re.search(r"^\[Install\]\s*$", unit, re.M) and re.search(r"^WantedBy=multi-user\.target\s*$", unit, re.M)
    assert re.search(r"^Restart=always\s*$", unit, re.M)


def test_catalog_consistent():
    assert len({b.family for b in ai_bots.CATALOG}) == len(ai_bots.CATALOG)
    for b in ai_bots.CATALOG:
        assert b.bot_class in ai_bots.CLASSES
        assert b.source is None or b.source in ai_bots.SOURCES
        assert b.rdns is None or b.rdns in ai_bots.RDNS
        assert not (b.source and b.rdns)
        assert all(u.startswith("https://") for u in ai_bots.SOURCES.values())
    # первое совпадение: семейство не должно перехватываться более ранним токеном
    for b in ai_bots.CATALOG:
        for t in b.tokens:
            assert ai_bots.classify("x " + t + "/1.0").family == b.family


# --- разбор записи журнала ----------------------------------------------------------------------------------------

def test_parse_entry_keeps_only_what_is_needed():
    v = ai_bots.parse_entry(entry(uri="/statya%2Dpro/?utm=SECRET#x"))
    assert v.bot.family == "GPTBot" and v.ip == GPT_IP and v.host == "blog.shop.ru" and not v.proxied
    assert v.path == "/statya-pro/" and v.day == date(2026, 12, 17)  # день по Москве


@pytest.mark.parametrize("kw", [
    {"status": 404}, {"status": 301}, {"status": 500}, {"method": "POST"}, {"ua": "Mozilla/5.0 Chrome/131"},
    {"host": "localhost"}, {"host": "[::1]:443"}, {"host": "a..b.ru"}, {"ip": "not-an-ip"},
    {"logger": "http.log.error"},
])
def test_parse_entry_rejects(kw):
    assert ai_bots.parse_entry(entry(**kw)) is None


def test_parse_entry_bad_input():
    for raw in (b"", b"{", b"[]", b'{"logger": "http.log.access.log0"}', b"\xff\xfe", b"x" * (70 * 1024)):
        assert ai_bots.parse_entry(raw) is None


def test_parse_entry_304_head_port_nul_and_proxy():
    v = ai_bots.parse_entry(entry(status=304, method="HEAD", host="Blog.Shop.RU:443", uri="/a%00b\x01c"))
    assert v.host == "blog.shop.ru" and v.path == "/abc"
    assert ai_bots.parse_entry(entry(uri="/" + "я" * 400)).path == ("/" + "я" * 400)[:300]
    assert ai_bots.parse_entry(entry(uri="//index.html")).path == "/index.html"
    assert ai_bots.parse_entry(entry(uri="/a//b///c")).path == "/a/b/c"
    assert ai_bots.parse_entry(entry(proxy=True)).proxied
    assert not ai_bots.parse_entry(entry(proxy=False)).proxied
    # прежний формат с заголовками
    assert ai_bots.parse_entry(entry(headers={"X-Forwarded-For": ["1.2.3.4"]})).proxied
    assert ai_bots.parse_entry(entry(headers={"cf-ray": ["x"]})).proxied
    assert ai_bots.parse_entry(entry(headers={"CDN-Loop": ["cloudflare"]})).proxied
    assert not ai_bots.parse_entry(entry(headers={})).proxied


# --- проверка адреса ----------------------------------------------------------------------------------------------

def test_verify_statuses():
    r = ranges(openai_gptbot=["203.0.113.0/24"])
    f = ai_bots.FAMILIES
    gpt, meta, yandex = f["GPTBot"], f["Meta-ExternalAgent"], f["YandexBot"]
    assert ai_bots.verify(gpt, GPT_IP, False, r, TS) == ai_bots.CONFIRMED
    assert ai_bots.verify(gpt, FAKE_IP, False, r, TS) == ai_bots.FAKE
    # IPv6, а у источника только IPv4: проверить нечем, не «подделка»
    assert ai_bots.verify(gpt, "2001:db8::1", False, r, TS) == ai_bots.UNCONFIRMED
    r6 = ranges(openai_gptbot=["203.0.113.0/24"])
    r6.nets["openai_gptbot"].append(__import__("ipaddress").ip_network("2001:db8:1::/48"))
    assert ai_bots.verify(gpt, "2001:db8::1", False, r6, TS) == ai_bots.FAKE
    assert ai_bots.verify(gpt, "2001:db8:1::5", False, r6, TS) == ai_bots.CONFIRMED
    # источник не подтвержден первично (Common Crawl): промах не «подделка»
    rc = ranges(commoncrawl=["203.0.113.0/24"])
    assert ai_bots.verify(f["CCBot"], FAKE_IP, False, rc, TS) == ai_bots.UNCONFIRMED
    assert ai_bots.verify(f["CCBot"], GPT_IP, False, rc, TS) == ai_bots.CONFIRMED
    assert ai_bots.verify(gpt, FAKE_IP, True, r, TS) == ai_bots.UNCONFIRMED  # через посредника не обвиняем
    assert ai_bots.verify(gpt, FAKE_IP, False, r, TS + 8 * 86400) == ai_bots.UNCONFIRMED  # диапазоны устарели
    assert ai_bots.verify(ai_bots.FAMILIES["ClaudeBot"], FAKE_IP, False, r, TS) == ai_bots.UNCONFIRMED  # не загружены
    assert ai_bots.verify(meta, FAKE_IP, False, r, TS) == ai_bots.NO_RANGES
    assert ai_bots.verify(yandex, FAKE_IP, False, r, TS, True) == ai_bots.CONFIRMED
    assert ai_bots.verify(yandex, FAKE_IP, False, r, TS, False) == ai_bots.FAKE
    assert ai_bots.verify(yandex, FAKE_IP, False, r, TS, None) == ai_bots.UNCONFIRMED


def test_parse_ranges():
    nets = ai_bots.parse_ranges(json.dumps({"creationTime": "x", "prefixes": [
        {"ipv4Prefix": "203.0.113.0/24"}, {"ipv6Prefix": "2001:db8::/32"}, {"ipv4Prefix": "bad"}, "junk"]}).encode())
    assert [str(n) for n in nets] == ["203.0.113.0/24", "2001:db8::/32"]
    for raw in (b'{"prefixes": []}', b"[]", b'{"prefixes": [{"ipv4Prefix": "x"}]}'):
        with pytest.raises(ValueError):
            ai_bots.parse_ranges(raw)


def test_rdns_matches_suffix_not_substring():
    s = ai_bots.RDNS["yandex"]
    assert ai_bots.rdns_matches(["spider-1.yandex.com."], s)
    assert not ai_bots.rdns_matches(["yandex.com.evil.ru", "fakeyandex.ru"], s)


def test_rdns_check_forward_confirmed(monkeypatch):
    monkeypatch.setattr(socket, "gethostbyaddr", lambda ip: ("spider.yandex.com", [], [ip]))
    monkeypatch.setattr(socket, "getaddrinfo", lambda n, p: [(0, 0, 0, "", ("5.255.253.1", 0))])
    assert ai_bots_service.rdns_check("5.255.253.1", ai_bots.RDNS["yandex"]) is True
    assert ai_bots_service.rdns_check("1.1.1.1", ai_bots.RDNS["yandex"]) is False  # имя не ведет обратно
    monkeypatch.setattr(socket, "gethostbyaddr", lambda ip: ("host.evil.ru", [], [ip]))
    assert ai_bots_service.rdns_check("5.255.253.1", ai_bots.RDNS["yandex"]) is False

    def no_ptr(ip):
        raise socket.herror(1, "Unknown host")

    def try_again(ip):
        raise socket.herror(2, "Host name lookup failure")

    monkeypatch.setattr(socket, "gethostbyaddr", no_ptr)
    assert ai_bots_service.rdns_check("5.255.253.1", ai_bots.RDNS["yandex"]) is False
    monkeypatch.setattr(socket, "gethostbyaddr", try_again)
    assert ai_bots_service.rdns_check("5.255.253.1", ai_bots.RDNS["yandex"]) is None


# --- накопление и свертка -----------------------------------------------------------------------------------------

def test_pending_cap_and_give_back(monkeypatch):
    monkeypatch.setattr(ai_bots.Pending, "MAX_KEYS", 2)
    p = ai_bots.Pending()
    for i in range(4):
        p.add(ai_bots.parse_entry(entry(uri="/p%d" % i)))
    p.add(ai_bots.parse_entry(entry(uri="/p0")))
    assert len(p.counts) == 2 and p.dropped == 2 and p.received == 5
    taken = p.take()
    p.add(ai_bots.parse_entry(entry(uri="/q")))
    p.give_back(taken)
    # /p0 (2 визита) вернулся, /p1 не поместился: предел ключей держится и при возврате
    assert sum(p.counts.values()) == 3 and p.dropped == 2 + 1


def test_roll_up_drops_address_and_caps_paths(monkeypatch):
    monkeypatch.setattr(ai_bots, "MAX_PATHS_PER_DAY", 2)
    p = ai_bots.Pending()
    for uri in ("/a", "/a", "/b", "/c"):
        p.add(ai_bots.parse_entry(entry(uri=uri)))
    p.add(ai_bots.parse_entry(entry(host="blog.unknown.ru")))
    cid = uuid.uuid4()
    rows, unknown = ai_bots.roll_up(p.take(), {"blog.shop.ru": cid}, lambda b, ip, px: ai_bots.CONFIRMED,
                                    {(cid, date(2026, 12, 17)): {"/old"}})
    assert unknown == 1
    keys = {k[4]: n for k, n in rows.items()}
    assert keys == {"/a": 2, ai_bots.OTHER_PATHS: 2}  # «/old» уже занял одно место из двух
    assert all(GPT_IP not in map(str, k) for k in rows)


# --- служба и база ------------------------------------------------------------------------------------------------

def make_client(db, host="blog.shop.ru", verified=True, enabled=True, slug=None):
    c = Client(name="K", slug=slug or "c-" + uuid.uuid4().hex[:8])
    db.add(c)
    db.flush()
    db.add(ClientBlog(client_id=c.id, host=host, verify_token="a" * 32, verified_at=now() if verified else None,
                      enabled=enabled))
    db.commit()
    return c.id


def collector(fetch=None):
    store = ai_bots_service.RangeStore("/nonexistent-dir")
    store.ranges = ranges(openai_gptbot=["203.0.113.0/24"])
    store.status = {"openai_gptbot": {"ok": True, "loaded_at": "x", "prefixes": 1}}
    return ai_bots_service.Collector(session_factory(), store, ai_bots_service.Rdns(check=lambda ip, s: True),
                                     clock=lambda: TS)


def test_flush_writes_only_aggregates(db):
    cid = make_client(db)
    col = collector()
    for _ in range(3):
        col.feed(entry())
    col.feed(entry(ip=FAKE_IP))
    col.feed(entry(ua="Mozilla/5.0 (compatible; YandexBot/3.0)", ip="5.255.253.1"))
    col.feed(entry(ua="meta-externalagent/1.1", ip=FAKE_IP, uri="/x"))
    col.feed(entry(host="blog.other.ru"))
    col.feed(entry(ua="Chrome/131"))  # человек: не учитывается совсем
    col.feed(b"garbage")
    r = col.flush()
    assert r == {"saved": 4, "visits": 7, "unknown_host": 1}
    col.feed(entry())
    col.flush()
    db.expire_all()
    rows = {(v.family, v.path, v.verification): v.hits for v in db.scalars(select(AiBotVisit))}
    assert rows == {("GPTBot", "/statya", "confirmed"): 4, ("GPTBot", "/statya", "fake"): 1,
                    ("YandexBot", "/statya", "confirmed"): 1, ("Meta-ExternalAgent", "/x", "no_ranges"): 1}
    assert {v.client_id for v in db.scalars(select(AiBotVisit))} == {cid}
    state = db.get(AiBotCollector, 1)
    assert state.received == 8 and state.unknown_host == 1 and state.ranges["openai_gptbot"]["ok"] is True
    # ни адреса, ни строки агента, ни строки запроса нигде в двух таблицах
    dump = json.dumps([list(map(str, r)) for t in ("ai_bot_visit", "ai_bot_collector")
                       for r in db.execute(text("SELECT * FROM %s" % t)).all()])
    for secret in (GPT_IP, FAKE_IP, "5.255.253", "utm_source", "Mozilla", "compatible"):
        assert secret not in dump


def test_flush_unverified_or_disabled_blog_is_not_counted(db):
    make_client(db, host="blog.shop.ru", verified=False)
    make_client(db, host="blog.off.ru", enabled=False)
    col = collector()
    col.feed(entry())
    col.feed(entry(host="blog.off.ru"))
    assert col.flush()["unknown_host"] == 2
    assert db.scalars(select(AiBotVisit)).all() == []


def test_flush_failure_keeps_counts_in_memory(db):
    make_client(db)
    col = collector()
    col.feed(entry())

    def broken():
        raise RuntimeError("db down")

    good, col.factory = col.factory, broken
    assert col.flush() == {"saved": 0, "error": 1}
    assert sum(col.pending.counts.values()) == 1
    col.factory = good
    col.feed(entry())
    col.flush()
    assert db.scalar(select(AiBotVisit.hits)) == 2


def test_path_cap_across_flushes(db, monkeypatch):
    monkeypatch.setattr(ai_bots, "MAX_PATHS_PER_DAY", 2)
    make_client(db)
    col = collector()
    col.feed(entry(uri="/a"))
    col.feed(entry(uri="/b"))
    col.flush()
    col.feed(entry(uri="/c"))
    col.feed(entry(uri="/a"))
    col.flush()
    db.expire_all()
    assert {v.path: v.hits for v in db.scalars(select(AiBotVisit))} == {"/a": 2, "/b": 1, ai_bots.OTHER_PATHS: 1}


def test_range_store_refresh_and_cache(tmp_path):
    good = json.dumps({"prefixes": [{"ipv4Prefix": "203.0.113.0/24"}]}).encode()

    def fetch(url):
        if url == ai_bots.SOURCES["openai_gptbot"]:
            return good
        raise ValueError("http_404")

    s = ai_bots_service.RangeStore(str(tmp_path), fetch=fetch)
    assert s.refresh(TS) == len(ai_bots.SOURCES) - 1
    assert s.status["openai_gptbot"]["ok"] and s.status["anthropic"] == {"ok": False, "error": "http_404",
                                                                          "loaded_at": None, "prefixes": 0}
    # сбой следующей загрузки не стирает прежние диапазоны
    s.fetch = lambda url: (_ for _ in ()).throw(OSError("net"))
    s.refresh(TS + 10)
    assert s.ranges.fresh("openai_gptbot", TS + 10) and s.status["openai_gptbot"]["error"] == "OSError"
    s2 = ai_bots_service.RangeStore(str(tmp_path))
    s2.load_cache()
    assert s2.ranges.loaded_at["openai_gptbot"] == TS and s2.status["openai_gptbot"]["from"] == "cache"
    assert "203.0.113" not in json.dumps(s2.status)


def test_retention_purges_old_rows(db):
    cid = make_client(db)
    today = now().astimezone(ai_bots.MSK).date()
    for d in (today - timedelta(days=401), today - timedelta(days=399)):
        db.add(AiBotVisit(client_id=cid, day=d, family="GPTBot", bot_class="ai_training", path="/", verification="fake",
                          hits=1, updated_at=now()))
    db.commit()
    out = audit_retention.run(session_factory())
    assert out["ai_bot_rows_purged"] == 1
    db.expire_all()
    assert [v.day for v in db.scalars(select(AiBotVisit))] == [today - timedelta(days=399)]


# --- кабинет ------------------------------------------------------------------------------------------------------

def visit(db, cid, family, status, hits, path="/statya", day=None):
    bot = ai_bots.FAMILIES[family]
    db.add(AiBotVisit(client_id=cid, day=day or now().astimezone(ai_bots.MSK).date(), family=family,
                      bot_class=bot.bot_class, path=path, verification=status, hits=hits, updated_at=now()))


def test_cabinet_states_and_numbers(web, db):
    sign_in(web)
    assert web.put("/api/site", json={"url": "shop.ru", "engine": "wordpress"}, headers=H).status_code == 200
    cid = client_of(db)
    r = web.get("/api/ai-bots")
    assert r.status_code == 200 and r.json()["state"] == "no_blog" and "не цитирование" in r.json()["note"]
    blog = ClientBlog(client_id=cid, host="blog.shop.ru", verify_token="a" * 32)
    db.add(blog)
    db.commit()
    assert web.get("/api/ai-bots").json()["state"] == "blog_not_live"
    blog.verified_at = now()
    db.commit()
    assert web.get("/api/ai-bots").json()["state"] == "no_collector"
    db.add(AiBotCollector(id=1, started_at=now(), flushed_at=now(), ranges={}))
    visit(db, cid, "ChatGPT-User", "confirmed", 3, path="/kak-vybrat")
    visit(db, cid, "GPTBot", "fake", 7)
    visit(db, cid, "Meta-ExternalAgent", "no_ranges", 2)
    visit(db, cid, "Googlebot", "confirmed", 5, path="/search-only")
    visit(db, cid, "GPTBot", "confirmed", 4, day=date(2020, 1, 1))  # вне окна
    other = make_client(db, host="blog.other.ru")
    visit(db, other, "ChatGPT-User", "confirmed", 100, path="/chuzhoe")
    db.commit()
    body = web.get("/api/ai-bots?days=7").json()
    assert body["state"] == "ok" and body["collector"]["fresh"] is True and body["host"] == "blog.shop.ru"
    classes = {c["class"]: (c["hits"], c["confirmed"]) for c in body["classes"]}
    assert classes == {"ai_user": (3, 3), "ai_training": (2, 0), "search": (5, 5), "ai_search": (0, 0)}
    assert body["fake_hits"] == 7
    assert [p["path"] for p in body["top_paths"]] == ["/kak-vybrat", "/statya"]  # поисковики и подделки не входят
    fam = {f["family"]: f for f in body["families"]}
    assert fam["GPTBot"]["hits"] == 0 and fam["GPTBot"]["by_status"]["fake"] == 7
    assert "/chuzhoe" not in json.dumps(body)
    assert web.get("/api/ai-bots?days=0").status_code == 422
    assert web.get("/api/ai-bots?days=91").status_code == 422
    # служба давно не писала: числа есть, но помечены несвежими
    db.get(AiBotCollector, 1).flushed_at = now() - timedelta(hours=2)
    db.commit()
    assert web.get("/api/ai-bots").json()["collector"]["fresh"] is False


def test_cabinet_requires_login(db):
    web = TestClient(__import__("echo_api.main", fromlist=["app"]).app)
    assert web.get("/api/ai-bots").status_code == 401
