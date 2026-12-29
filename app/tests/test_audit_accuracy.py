"""Диагностика без ложных находок и пропусков (30.12.2026): на каждую ошибку пара «ложное срабатывание» и «пропуск»."""
import datetime as dt
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from echo_api import (
    audit_checks,
    audit_crawl,
    audit_links,
    audit_pages,
    audit_pdf,
    audit_service,
    robots_txt,
    site_diagnostics,
    site_plan,
    site_plan_changes,
)
from echo_api import site_probe as sp
from tests.test_audit_checks import GOOD
from tests.test_audit_pages import PROBE, crawl_of, pg

HOST = "https://shop.example"


def parse(html, url=HOST + "/x", headers=(), truncated=False, status=200):
    body = html if isinstance(html, bytes) else html.encode()
    headers = [("content-type", "text/html"), *headers] if not any(k == "content-type" for k, _v in headers) else list(headers)
    return audit_crawl.parse_page(url, sp.Response(url, status, headers, body, truncated, [], 100))


def site(probe=None, crawl=None):
    return {c["id"]: c for c in audit_checks.build(probe or PROBE, crawl=crawl)["checks"]}


def found(pages):
    return {i["id"]: i for i in audit_pages.analyze(pages)}


# ---------------------------------------------------------------- robots.txt

ALL, YANDEX, GOOGLE = "blocks_all", "blocks_yandex", "blocks_google"


@pytest.mark.parametrize("text,closed", [
    ("User-agent: *\nDisallow: /\n", {ALL, YANDEX, GOOGLE}),
    ("User-agent: *\nDisallow: /\n\nUser-agent: Yandex\nAllow: /\n\nUser-agent: Googlebot\nAllow: /\n", set()),  # остальные роботы не поиск
    ("User-agent: Googlebot\nDisallow: /\n\nUser-agent: *\nAllow: /\n", {GOOGLE}),
    ("User-agent: Googlebot/2.1\nDisallow: /\n", {GOOGLE}),
    ("User-agent: Yandex\nDisallow: /\n\nUser-agent: YandexBot\nDisallow:\n", set()),  # группа YandexBot отменяет Yandex
    ("User-agent: Yandex\nDisallow:\n\nUser-agent: YandexBot\nDisallow: /\n", {YANDEX}),
    ("User-agent: *\nDisallow: /\nAllow: /$\n", {ALL, YANDEX, GOOGLE}),  # открыта одна главная
    ("User-agent: *\nDisallow: /\nAllow: /$\nAllow: /catalog/\n", set()),  # открыто нужное, остальное закрыто нарочно
    ("User-agent: *\nDisallow: /\nAllow: /$\nAllow: /*.css$\nAllow: /sitemap.xml\n", {ALL, YANDEX, GOOGLE}),  # файлы это не страницы
    ("User-agent: *\nDisallow: /\nAllow: /$\nAllow: /about.html$\n", set()),
    ("User-agent: *\nDisallow: /\nAllow: /catalog/\n", {ALL, YANDEX, GOOGLE}),  # главная закрыта
    ("User-agent: *\nDisallow: /*\n", {ALL, YANDEX, GOOGLE}),
    ("User-agent: *\nAllow: /\nDisallow: /*\nAllow: /$\n", {ALL, YANDEX, GOOGLE}),  # `Allow: /` короче запрета и не действует
    ("User-agent: *\nDisallow: /*?\nDisallow: /cart\n", set()),
    ("User-agent: *\n" + "Disallow: /p\n" * 6000 + "User-agent: Yandex\nDisallow: /\n", {YANDEX}),  # запрет в конце большого файла
])
def test_robots_tells_who_is_closed(text, closed):
    got = sp.parse_robots(text)
    assert {k for k in (ALL, YANDEX, GOOGLE) if got[k]} == closed


@pytest.mark.parametrize("rules,path,allowed", [
    ("Disallow: /a*b*c", "/a1b2c3", False), ("Disallow: /a*b*c", "/a1c2b3", True), ("Disallow: /a*x*c", "/a1b2c3", True),
    ("Disallow: /ab*b$", "/ab", True), ("Disallow: /ab*b$", "/abb", False), ("Disallow: /a*", "/abc", False), ("Disallow: /a*b", "/ac", True),
    ("Disallow: /shop/sale\nAllow: /shop", "/shop/sale", False), ("Allow: /shop\nDisallow: /shop", "/shop", True),
    ("Disallow: /shop\nAllow: /shop", "/shop", True), ("Allow: /a\nDisallow: /b", "/a", True), ("Disallow: /shop\nDisallow: /shop", "/shop", False),
    ("Allow: /shop/sale\nDisallow: /shop", "/shop/sale", True), ("Disallow: /p\n" * 3 + "Disallow: /q", "/q", True),
])
def test_robots_rules_by_the_standard(rules, path, allowed):
    assert robots_txt.Rules("Disallow: /\nUser-agent: *\n" + rules, max_rules=3).allowed(path) is allowed


def test_robots_other_lines():
    got = robots_txt.Rules("User-agent: *\nSitemap: https://shop.example/s.xml\nSitemap:\nHost: 5\nCrawl-delay: 2\nCrawl-delay: x\n")
    assert got.sitemaps == ["https://shop.example/s.xml"] and got.delay() == 2
    for bad in ("nan", "inf", "-1", "86400"):
        assert robots_txt.Rules("User-agent: *\nCrawl-delay: %s" % bad).delay() == 0
    assert robots_txt.Rules(None).allowed("/") and robots_txt.Rules("User-agent: Робот\nDisallow: /").allowed("/")


def test_robots_check_names_the_engine_and_missing_file_is_a_warning():
    def robots(**kw):
        return site(dict(GOOD, robots={"status": "ok", "exists": True, "sitemaps": [], **kw}))["robots"]

    assert robots(blocks_google=True)["summary"] == "robots.txt закрывает сайт от Google"
    assert robots(blocks_yandex=True)["summary"].endswith("от Яндекса")
    both = robots(blocks_all=True, blocks_yandex=True, blocks_google=True)
    assert both["summary"].endswith("от Яндекса и Google") and both["severity"] == "error"
    none = robots(exists=False)
    assert (none["status"], none["severity"]) == ("problem", "warning")


def test_diagnostics_see_a_site_closed_for_google_only():
    raw = {"status": "ok", "url": "https://shop.example", "final_url": "https://shop.example/", "response": {"status": 200},
           "noindex": {"status": "ok", "noindex": False}, "robots": {"status": "ok", "blocks_google": True}}
    assert site_diagnostics.diagnose(raw, "shop.example")["indexing"]["action"] == "review_indexing"


@pytest.mark.parametrize("text,answers,training", [
    ("User-agent: *\nDisallow: /\n", list(robots_txt.ANSWER_BOTS), list(robots_txt.TRAINING_BOTS)),
    ("User-agent: Yandex\nDisallow: /\n", ["yandexadditional"], []),
    ("User-agent: YandexAdditionalBot\nDisallow: /\n", ["yandexadditional"], []),
    ("User-agent: GPTBot\nDisallow: /\n", [], ["gptbot"]),
    ("User-agent: OAI-SearchBot\nDisallow: /\n", ["oai-searchbot"], []),
    ("User-agent: *\nDisallow: /admin\n", [], []),
])
def test_ai_robots_by_name_and_by_common_group(text, answers, training):
    assert robots_txt.Rules(text).ai_report() == {"blocked": answers, "training": training}


def test_closed_training_robots_do_not_lower_the_score():
    robots = {"status": "ok", "exists": True, "ai": {"blocked": [], "training": ["gptbot"]}}
    c = site(crawl=crawl_of([pg(0)], robots=robots))["geo_ai_bots"]
    assert c["status"] == "ok" and "GPTBot" in c["detail"]
    assert "обучения" not in site(crawl=crawl_of([pg(0)]))["geo_ai_bots"]["detail"]


# ---------------------------------------------------------------- разбор страницы

@pytest.mark.parametrize("head,headers,closed", [
    ("<meta name=robots content=none>", (), True), ("<meta name=yandex content=noindex>", (), True),
    ("<meta name=googlebot content=noindex>", (), True), ("<meta name=robots content='noindex, follow'>", (), True),
    ("", [("x-robots-tag", "noindex")], True), ("", [("x-robots-tag", "GPTBot: noindex")], False),
    ("<meta name=robots content='max-image-preview:none'>", (), False), ("<meta name=robots content='index, follow'>", (), False),
])
def test_noindex_of_a_page(head, headers, closed):
    assert parse("<head>%s</head>" % head, headers=headers)["noindex"] is closed


def test_counters_and_pixels_are_not_images():
    p = parse("<body><noscript><img src='https://mc.yandex.ru/watch/1'></noscript><img src='//mc.yandex.ru/watch/1'>"
              "<img src=/p.gif width=1 height='1px'><img src=/a.png width=1 height=300><img src=/b.png alt=''></body>")
    assert (p["imgs"], p["imgs_no_alt"]) == (2, 1)  # узкая высокая картинка остается картинкой


RU = "<html><head>%s<title>Доставка воды</title></head><body><h1>Вода</h1></body></html>"


@pytest.mark.parametrize("body,headers", [
    ((RU % "").encode("cp1251"), [("content-type", "text/html; charset=windows-1251")]),
    ((RU % '<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">').encode("cp1251"), ()),
    ((RU % "<script charset='utf-8' src=a.js></script><meta charset=windows-1251>").encode("cp1251"), ()),
    ((RU % "").encode("koi8-r"), [("content-type", "text/html; charset=KOI8-R")]),
    ((RU % "").encode(), [("content-type", "text/html; charset=windows-1251")]),  # объявлено неверно, а текст в UTF-8
])
def test_title_is_readable_in_any_known_charset(body, headers):
    assert parse(body, headers=headers)["title"] == "Доставка воды"


def test_utf8_cut_in_the_middle_of_a_letter_stays_utf8():
    r = sp.Response(HOST, 200, [("content-type", "text/html; charset=windows-1251")], "вода".encode()[:-1], True, [], 1)
    assert r.text == "вод"
    broken = sp.Response(HOST, 200, [("content-type", "text/html; charset=shift_jis")], b"\xff\xfeabc", False, [], 1)
    assert broken.text.endswith("abc")  # кодировка не из списка: как раньше, с заменой битых знаков


@pytest.mark.parametrize("body,contacts", [
    ("Звоните: 8 (800) 555-35-35", True), ("+7 (495) <b>123-45-67</b>", True), ("<p>+74951234567</p>", True), ("8‑916‑123‑45‑67", True),
    ("(495) 123-45-67", True), ("7 (495) 123-45-67", True), ("(4852) 12-34-56", True), ("+7.495.123.45.67", True), ("8 495 123–45–67", True),
    ("<a href='https://wa.me/74951234567'>Написать</a>", True), ("Обмен 08.03.2024 08.03.2025 (2024) 1234567", False),
    ("+375 29 123-45-67", True), ("Пишите на <span>info@shop.example</span>", True), ("<a href='tel:112'>112</a>", True),
    ("Продали 8 000 000 штук", False), ("ИНН 780412345678, ОГРН 1027800000000", False), ("Цена 8 990 руб., было 9 990", False),
    ("Работаем с 2010 по 2026 год, 8 лет", False), ("Цена @ опт", False), ("<script>var a='info@shop.example'</script>", False),
])
def test_contacts_in_plain_text(body, contacts):
    assert parse("<body>%s</body>" % body)["contacts"] is contacts


def test_contacts_may_live_on_another_page():
    away = site(crawl=crawl_of([pg(0, contacts=False), pg(1, contacts=True)]))["geo_contacts"]
    assert away["status"] == "ok" and "/p1" in away["summary"]
    assert site(crawl=crawl_of([pg(0, contacts=False), pg(1, contacts=False)]))["geo_contacts"]["status"] == "problem"
    assert site(crawl=crawl_of([pg(0, contacts=False, js_shell=True)]))["geo_contacts"]["status"] == "no_data"
    wall = pg(1, contacts=True, response_class="blocked")  # страница защиты: контакты на ней чужие
    assert site(crawl=crawl_of([pg(0, contacts=False), wall]))["geo_contacts"]["status"] == "problem"


# ---------------------------------------------------------------- страницы

def test_closed_cart_is_not_blamed_for_title_and_h1():
    cart = pg(1, noindex=True, title=None, description=None, h1=0, canonical=None, imgs_no_alt=2, in_sitemap=False, viewport=False)
    assert set(found([pg(0), cart, pg(2), pg(3), pg(4), pg(5)])) == {"page_noindex", "viewport_missing"}
    assert "h1_multiple" not in found([pg(1, noindex=True, h1=2)])
    assert {"title_missing", "h1_missing"} <= set(found([pg(0), dict(cart, noindex=False)]))
    assert site(crawl=crawl_of([pg(0), pg(1, noindex=True, h1=0, h2=0), pg(2, noindex=True, h1=0)]))["geo_structure"]["status"] == "ok"


def test_title_repeats_only_between_pages_of_their_own():
    same = "Каталог чая и кофе"
    url = "https://shop.ru/k"
    copies = [pg(0), pg(1, url=url, title=same, canonical=url), pg(2, url=url + "?sort=1", title=same, canonical="/k"),
              pg(3, url=url + "/page/2/", title=same, canonical=None), pg(4, url=url + "?PAGEN_1=2", title=same, canonical=None),
              pg(5, url="https://www.shop.ru/k/", title=same, canonical=None)]
    assert "title_duplicate" not in found(copies)
    two = found([*copies, pg(6, title=same, canonical=None, canonical_header="https://shop.ru/p6")])["title_duplicate"]
    assert (two["count"], two["pages"]) == (2, ["/k", "/p6"])
    assert "title_duplicate" in found([pg(1, title=same, canonical="http://[bad"), pg(2, title=same)])


def test_closed_pages_and_copies_by_header_are_not_judged():
    short = pg(1, noindex=True, title="Чай", description="Чай")
    assert not {"title_length", "description_length"} & set(found([pg(0), short]))
    copy = pg(1, title=pg(0)["title"], canonical=None, canonical_header="https://shop.ru/")
    assert "title_duplicate" not in found([pg(0), copy]) and "title_duplicate" in found([pg(0), dict(copy, canonical_header=None)])
    pages = [pg(0, h1=1, h2=1), pg(1, h1=1, h2=0), pg(2, h1=0, h2=1), pg(3, h1=0, h2=0)]
    assert "1 из 4" in str(site(crawl=crawl_of(pages))["geo_structure"])


def test_several_h1_is_only_a_hint():
    assert found([pg(0, h1=3)])["h1_multiple"]["severity"] == "info"
    assert site(crawl=crawl_of([pg(0, h1=3), pg(1, h1=2)]))["geo_structure"]["status"] == "ok"


# ---------------------------------------------------------------- сертификат

def certificate(name="shop.example", issuer=None, days=(-10, 10)):
    """(сертификат, ключ). issuer: пара удостоверяющего центра; None: подписан сам собой."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    signer, signer_key = (issuer[0].subject, issuer[1]) if issuer else (subject, key)
    now = dt.datetime.now(dt.UTC)
    ca = name == "ca"
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(signer).public_key(key.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(now + dt.timedelta(days=days[0])).not_valid_after(now + dt.timedelta(days=days[1]))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer_key.public_key()), critical=False)
         .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True)
         .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False))
    return b.sign(signer_key, hashes.SHA256()), key


def probe_with(pair, trusted, tmp_path):
    """Проба сайта, который отвечает настоящим TLS с этим сертификатом."""
    pem = tmp_path / "site.pem"
    pem.write_bytes(pair[0].public_bytes(serialization.Encoding.PEM) + pair[1].private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(pem)
    client = ssl.create_default_context(cadata=trusted[0].public_bytes(serialization.Encoding.PEM).decode())

    def connector(_ip, _port, timeout):
        near, far = socket.socketpair()
        near.settimeout(timeout)

        def serve():
            try:
                with server.wrap_socket(far, server_side=True) as s:
                    s.recv(65536)
                    s.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<title>ok</title>")
            except OSError:
                far.close()

        threading.Thread(target=serve, daemon=True).start()
        return near

    return sp.probe("https://shop.example", resolver=lambda _h, _p: ["93.184.216.34"], connector=connector, context=client,
                    same_site_only=True)


def test_bad_certificate_is_named(tmp_path):
    ca, stranger = certificate("ca"), certificate("ca")
    assert "tls" not in probe_with(certificate(issuer=ca), ca, tmp_path)
    for pair, kind, severity in ((certificate(issuer=ca, days=(-10, -1)), "expired", "error"),
                                 (certificate("other.example", issuer=ca), "name", "error"),
                                 (certificate(), "self_signed", "error"),
                                 (certificate(issuer=stranger), "untrusted", "warning")):
        result = probe_with(pair, ca, tmp_path)
        assert (result["status"], result["reason_code"], result["tls"]) == ("unavailable", "tls", kind)
        https = site(result)["https"]  # сайт не открылся, а причина в отчете есть
        assert (https["status"], https["severity"], https["summary"]) == ("problem", severity, audit_checks.CERTS[kind][1])


def test_site_with_bad_certificate_is_checked_over_http(db):
    secure = {"status": "unavailable", "reason_code": "tls", "tls": "expired",
              "robots": {"status": "no_data", "reason": "первый запрос"}}

    def run(plain, url="https://shop.example", explicit=False):
        calls = []

        def prober(address):
            calls.append(address)
            return secure if address.startswith("https://") else plain

        row = audit_service.AuditReport(key_sha256=audit_service.key_hash(url + str(len(plain)) + str(explicit)), host="shop.example", url=url,
                                        status="queued")
        db.add(row)
        db.commit()
        audit_service._run_job(row.id, url, explicit, prober)
        db.refresh(row)
        return calls, row

    calls, row = run(dict(GOOD, https={"status": "ok", "final_https": False}))
    assert calls == ["https://shop.example", "http://shop.example"] and row.site_status == "ok"
    assert next(c for c in row.result["checks"] if c["id"] == "https")["summary"] == "Сертификат сайта просрочен"
    calls, row = run({"status": "unavailable", "reason_code": "connection", "reason": "y"})  # по http сайта тоже нет
    assert "первый запрос" in next(c for c in row.result["checks"] if c["id"] == "robots")["summary"]  # причина от первого запроса
    assert len(calls) == 2 and next(c for c in row.result["checks"] if c["id"] == "https")["status"] == "problem"
    assert len(run(GOOD, explicit=True)[0]) == 1  # адрес с https:// посетитель написал сам


# ---------------------------------------------------------------- отчет

def test_errors_are_shown_before_heavier_warnings():
    s = audit_checks.build(dict(GOOD, robots={"status": "ok", "exists": False}, https={"status": "ok", "final_https": False}))
    assert s["preview_ids"][:2] == ["https", "robots"]


def test_pdf_date_is_moscow_time():
    assert audit_pdf._when("2026-12-29T21:17:00Z") == "30.12.2026, 00:17 по Москве" and audit_pdf._when(None) == "нет данных"


def test_plan_runs_with_different_rules_are_not_compared():
    new = site_plan_changes.snapshot([], [], "2026-12-30", HOST)
    assert site_plan_changes.compare(new, new)["status"] == "ok"
    old = {k: v for k, v in new.items() if k != "rules"}
    assert site_plan_changes.compare(old, new)["status"] == "no_data"


# ---------------------------------------------------------------- связи страниц: обход настоящий, сайт подставной

def html(title, links=(), head="", body=None):
    text = body or " ".join("%s%d" % (title, n) for n in range(120))
    return ("<html lang=ru><head><title>%s: страница магазина</title><meta name=viewport content=x><meta name=description content='%s'>%s</head>"
            "<body><h1>%s</h1><h2>Раздел</h2><p>%s +7 495 123-45-67</p>%s</body></html>"
            % (title, "Описание страницы %s: что на ней есть, для кого она и что дальше" % title, head, title, text,
               "".join("<a href='%s'>%s</a>" % (u, u) for u in links)))


def report(pages, sitemap=None, **kw):
    """Отчет по сайту {путь: html | (код, html) | ('to', путь)}; остальные адреса отвечают 404."""
    calls = []

    def fetch(url, _limit):
        calls.append(url)
        path, chain = url.removeprefix(HOST), []
        if not url.startswith(HOST):
            raise sp.ProbeError("connection", "x")
        other = kw.get("other", (404, "нет"))
        while (item := pages.get(path, other))[0] == "to":
            chain.append((301, HOST + path))
            path = item[1]
        if path == "/sitemap.xml" and sitemap:
            body = "<urlset>%s</urlset>" % "".join("<url><loc>%s%s</loc></url>" % (HOST, u) for u in sitemap)
            return sp.Response(url, 200, [("content-type", "text/xml")], body.encode(), False, [], 10)
        status, body = item if isinstance(item, tuple) else (200, item)
        return sp.Response(HOST + path, status, [("content-type", "text/html")], body.encode(), False, chain, 100)

    probe = dict(PROBE, final_url=HOST + "/", url=HOST,
                 sitemap={"status": "ok", "exists": bool(sitemap), "url": HOST + "/sitemap.xml"})
    crawl = audit_crawl.crawl(probe, fetch=fetch, sleep=lambda _s: None, detail=True, missing=True, **kw.get("crawl", {}))
    stored = audit_links.extend(audit_checks.build(probe, crawl=crawl), crawl)
    return {i["id"]: i for i in stored["pages"]["issues"]}, calls, stored


def test_healthy_site_gets_no_link_findings():
    issues, calls, _s = report({"/": html("Главная", ["/a", "/k", "/k?sort=1"]), "/a": html("Чай", ["/", "/k"]),
                                "/k": html("Кофе", ["/", "/k/page/2/"], "<link rel=canonical href='/k'>"),
                                "/k?sort=1": html("Кофе", ["/"], "<link rel=canonical href='/k'>"),
                                "/k/page/2/": html("Кофе", ["/"])}, sitemap=["/", "/a", "/k"])
    assert set(issues) <= {"canonical_missing"}
    assert sum("ech" in c and "proverka" in c for c in calls) == 1  # один запрос к адресу, которого нет


def test_broken_link_is_reported_once_with_its_source():
    issues, _c, stored = report({"/": html("Главная", ["/a", "/gone"]), "/a": html("Чай", ["/"])})
    assert "page_status" not in issues and issues["broken_links"]["severity"] == "error"
    assert issues["broken_links"]["pages"] == ["/gone (страницы нет, код 404), ссылки с /"] and issues["broken_links"]["fix"]
    both, _c, _s = report({"/": html("Главная", ["/gone"])}, sitemap=["/", "/old"])
    assert "page_status" not in both and both["sitemap_errors"]["pages"] == ["/old"]  # каждая страница названа своей находкой
    text = audit_checks.pages(stored, False)  # до заявки ни адресов, ни советов
    assert all("pages" not in i and "fix" not in i for i in text["issues"])


def test_general_finding_stays_when_the_exact_one_covers_only_some_pages():
    links = [pg(2)["url"]]
    crawl = crawl_of([pg(0, links=links), pg(1, status=500), pg(2, status=404)])
    issues = {i["id"]: i for i in audit_links.extend(audit_checks.build(PROBE, crawl=crawl), crawl)["pages"]["issues"]}
    assert issues["page_status"]["count"] == 2 and issues["broken_links"]["count"] == 1


def test_pages_that_differ_only_in_the_query_are_two_pages():
    pages = [dict(pg(1), url="https://example.ru/item?id=%d" % n, canonical=None) for n in (1, 2)]
    assert len(audit_pages.own_pages(pages)) == 2


def test_site_that_opens_any_address_is_not_blamed_for_slashes_too():
    home = {"/": html("Главная", ["/a"]), "/a": html("Чай", ["/"])}
    assert "dup_slash" in report(dict(home, **{"/a/": html("Чай", ["/"])}))[0]
    issues = report(home, other=html("Не найдено"))[0]
    assert "soft_404" in issues and "dup_slash" not in issues


def test_error_page_without_links_keeps_the_general_finding():
    crawl = crawl_of([pg(0, links=[]), pg(1, status=500)])
    ids = {i["id"] for i in audit_links.extend(audit_checks.build(PROBE, crawl=crawl), crawl)["pages"]["issues"]}
    assert "page_status" in ids and "broken_links" not in ids


def test_copies_redirects_and_sitemap_conflicts():
    same = " ".join("слово%d" % n for n in range(120))
    issues, _c, _s = report({"/": html("Главная", ["/a", "/b", "/old", "/closed", "/slash"]), "/a": html("Чай", ["/"], body=same),
                             "/b": html("Чай", ["/"], body=same), "/old": ("to", "/mid"), "/mid": ("to", "/a2"), "/a2": html("Мед", ["/"]),
                             "/closed": html("Вход", ["/"], "<meta name=robots content=noindex>"), "/slash": html("Сыр", ["/"]),
                             "/slash/": html("Сыр", ["/"])}, sitemap=["/", "/a", "/b", "/closed", "/slash"])
    assert issues["dup_content"]["count"] == 2 and not {"title_duplicate", "dup_description"} & set(issues)
    assert issues["redirect_chain"]["count"] == 1 and issues["sitemap_noindex"]["pages"] == ["/closed"]
    assert "page_noindex" not in issues and issues["dup_slash"]["pages"] == ["/slash"]


def test_one_breakage_is_one_finding_even_after_a_redirect():
    pages = {"/": html("Главная", ["/a"]), "/a": html("Чай", ["/"]), "/o": ("to", "/dead"), "/n": ("to", "/closed"),
             "/closed": html("Вход", ["/"], "<meta name=robots content=noindex>")}
    issues = report(pages, sitemap=["/", "/a", "/o", "/n"])[0]
    assert issues["sitemap_errors"]["pages"] == ["/o"] and issues["sitemap_noindex"]["pages"] == ["/n"]
    assert not {"page_status", "page_noindex", "sitemap_redirects"} & set(issues)


def test_right_links_are_not_blamed_for_an_old_address_in_the_sitemap():
    pages = {"/": html("Главная", ["/a/"]), "/a": ("to", "/a/"), "/a/": html("Чай", ["/"])}
    issues = report(pages, sitemap=["/", "/a"])[0]
    assert issues["sitemap_redirects"]["pages"] == ["/a → /a/"] and "internal_redirects" not in issues
    linked = report(dict(pages, **{"/": html("Главная", ["/a"])}))[0]
    assert linked["internal_redirects"]["pages"] == ["/a → /a/ (ссылок: 1)"]


def test_redirect_that_changes_only_http_or_www_shows_whole_addresses():
    crawl = crawl_of([pg(0, links=["http://example.ru/p1"]),
                      dict(pg(1), url="https://example.ru/p1", requested="http://example.ru/p1", redirects=1)])
    issues = {i["id"]: i for i in audit_links.extend(audit_checks.build(PROBE, crawl=crawl), crawl)["pages"]["issues"]}
    assert issues["internal_redirects"]["pages"] == ["http://example.ru/p1 → https://example.ru/p1 (ссылок: 1)"]
    assert site_plan._row_addr(issues["internal_redirects"]["pages"][0]) == site_plan._row_addr("/p1 → /p2") == "/p1"


def test_page_refused_to_our_robot_is_not_an_error_of_the_site():
    crawl = crawl_of([pg(0, links=[]), dict(pg(1, status=403), response_class="blocked")])
    ids = {i["id"] for i in audit_links.extend(audit_checks.build(PROBE, crawl=crawl), crawl)["pages"]["issues"]}
    assert "pages_blocked" not in ids


def test_one_page_site_is_not_told_to_link_somewhere():
    assert "no_outgoing_links" not in report({"/": html("Главная", ["#order", "tel:+74951234567", "/price.pdf"])})[0]
    more = crawl_of([pg(0, links=[], links_hidden=False)], found=5)  # страниц на сайте больше, чем прочитано
    assert "no_outgoing_links" in {i["id"] for i in audit_links.extend(audit_checks.build(PROBE, crawl=more), more)["pages"]["issues"]}
    two = report({"/": html("Главная", ["/a"]), "/a": html("Чай")})[0]
    assert two["no_outgoing_links"]["pages"] == ["/a"]


def test_page_with_an_id_in_the_query_may_not_point_to_the_home_page():
    to_home = "<link rel=canonical href='/'>"
    pages = {"/": html("Главная", ["/?page_id=2", "/?sort=1"]), "/?page_id=2": html("Чай", ["/"], to_home),
             "/?sort=1": html("Главная", ["/"], to_home)}
    assert report(pages)[0]["canonical_other"]["pages"] == ["/?page_id=2 → /"]


@pytest.mark.parametrize("delay", [80000, 15])
@pytest.mark.parametrize("home", [html("Главная"), html("Главная", ["/a"]), (200, "%PDF", "application/pdf")])
def test_huge_crawl_delay_never_puts_the_queue_to_sleep(home, delay):
    naps, calls = [], []

    def fetch(url, _limit):
        calls.append(url)
        if url.endswith("/robots.txt"):
            return sp.Response(url, 200, [], b"User-agent: *\nCrawl-delay: %d\n" % delay, False, [], 1)
        body, kind = (home[1], home[2]) if isinstance(home, tuple) else (home, "text/html")
        if url.endswith("/sitemap.xml"):
            body, kind = "<urlset><url><loc>%s/b</loc></url></urlset>" % HOST, "text/xml"
        return sp.Response(url, 200, [("content-type", kind)], body.encode(), False, [], 1)

    probe = dict(PROBE, final_url=HOST + "/", url=HOST,
                 sitemap={"status": "ok", "exists": isinstance(home, tuple), "url": HOST + "/sitemap.xml"})
    crawl = audit_crawl.crawl(probe, fetch=fetch, sleep=naps.append, detail=True, missing=True)
    assert naps == [] and [c for c in calls if not c.endswith((".txt", ".xml"))] == [HOST + "/"]
    assert crawl["missing"] is None and crawl["variants"] is None


def test_bad_certificate_does_not_stop_the_crawl_over_http():
    plain, calls = HOST.replace("https://", "http://"), []

    def fetch(url, _limit):
        calls.append(url)
        if not url.startswith("http://"):
            raise sp.ProbeError("tls", "x")
        kind, body = "text/html", html("Главная", [HOST + "/a", plain + "/c", "/price.pdf"])
        if url.endswith("/sitemap.xml"):
            kind, body = "text/xml", "<urlset><url><loc>%s/b</loc></url></urlset>" % HOST
        return sp.Response(url, 404 if url.endswith(".txt") else 200, [("content-type", kind)], body.encode(), False, [], 1)

    probe = dict(PROBE, final_url=plain + "/", url=plain, sitemap={"status": "ok", "exists": True, "url": plain + "/sitemap.xml"})
    got = audit_crawl.crawl(dict(probe, tls="expired"), fetch=fetch, sleep=lambda _s: None)
    assert [p["url"] for p in got["pages"]] == [plain + "/", plain + "/b", plain + "/a", plain + "/c"]
    calls.clear()
    audit_crawl.crawl(probe, fetch=fetch, sleep=lambda _s: None)  # сертификат в порядке: адреса сайта не меняем
    assert HOST + "/a" in calls


def test_canonical_with_nul_does_not_hang_the_report(db):
    def fetch(url, _limit):
        text = "нет" if url.endswith(".txt") else html("Главная", head="<link rel=canonical href='/z\x00q'>")
        return sp.Response(url, 404 if url.endswith(".txt") else 200, [("content-type", "text/html")], text.encode(), False, [], 1)

    def prober(_url):
        return dict(PROBE, final_url=HOST + "/", url=HOST)

    prober.crawl = lambda probe, progress=None: audit_crawl.crawl(probe, fetch=fetch, sleep=lambda _s: None, detail=True)
    row = audit_service.AuditReport(key_sha256=audit_service.key_hash("nul"), host="shop.ru", url=HOST, status="queued")
    db.add(row)
    db.commit()
    audit_service._run_job(row.id, HOST, True, prober)
    db.refresh(row)
    assert row.status == "done" and "/ → /zq" in str(row.result["pages"])


def test_soft_404_and_answers_that_prove_nothing():
    home = {"/": html("Главная")}
    assert report(home, other=html("Не найдено"))[0]["soft_404"]["severity"] == "warning"
    assert "soft_404" in report(home, other=("to", "/"))[0]
    wall = "<title>Just a moment...</title>"
    for other in ((404, "нет"), (410, "нет"), (403, "нет"), (503, "сбой"), wall):
        assert "soft_404" not in report(home, other=other)[0]


def test_extra_requests_stop_at_the_deadline_and_obey_robots():
    pages = {"/": html("Главная", ["/a", "/b"]), "/a": html("Чай", ["/"]), "/b": html("Мед", ["/"])}
    assert len([c for c in report(pages)[1] if "proverka" in c or c.endswith(("/a/", "/b/"))]) == 3
    now = [0.0]

    def clock():
        return now[0]

    for at in (90.0, 89.7):  # до срока меньше паузы: ждать ее уже незачем
        now[0] = 0.0

        def progress(*_a, at=at):  # последнее чтение страницы закончилось ровно к сроку
            now[0] = at

        late = report(pages, crawl={"clock": clock, "progress": progress, "max_pages": 2})[1]
        assert not [c for c in late if "proverka" in c or c.endswith("/a/") or "//www." in c]
    now[0] = 0.0
    asked, rules = [], robots_txt.Rules("")

    def slow(url, _limit):  # первый же вариант ответил так долго, что срок вышел
        asked.append(url)
        now[0] = 90.0
        raise sp.ProbeError("timeout", "x")

    audit_crawl._variants(slow, [pg(0), pg(1), pg(2)], ["shop.ru"], "shop.ru", rules, 0, lambda _s: None, lambda: now[0] >= 90)
    assert len(asked) == 1
    closed = dict(pages, **{"/robots.txt": (200, "x")})
    assert [c for c in report(closed)[1] if "proverka" in c]
    rules = robots_txt.Rules("User-agent: *\nDisallow: /echo-ai-\n")
    assert audit_crawl._missing_page(pytest.fail, HOST + "/", rules, 0, pytest.fail, lambda: False) is None

    def to_cart(_url, _limit):
        return sp.Response(HOST + "/cart", 200, [("content-type", "text/html")], html("Корзина").encode(), False, [], 1)

    closed_cart = robots_txt.Rules("User-agent: *\nDisallow: /cart\n")
    assert audit_crawl._missing_page(to_cart, HOST + "/", closed_cart, 0, lambda _s: None, lambda: False) is None
    plain = audit_crawl.crawl(dict(PROBE, final_url=HOST + "/", url=HOST), fetch=lambda url, _l: (
        pytest.fail(url) if "proverka" in url else sp.Response(url, 200, [("content-type", "text/html")], html("Чай").encode(), False, [], 1)),
        sleep=lambda _s: None, detail=True)
    assert plain["missing"] is None  # план оптимизации о несуществующем адресе не спрашивает


def test_report_without_pages_is_left_alone(monkeypatch):
    for crawl in (None, {"status": "no_data", "pages": []}, {"status": "ok", "pages": []}):
        stored = audit_checks.build(PROBE, crawl=crawl)
        assert audit_links.extend(stored, crawl) is stored
    crawl = crawl_of([pg(0, links=["https://shop.ru/p1"]), pg(1, status=404)])
    monkeypatch.setattr(audit_links, "CHECKS", (lambda *_a: 1 / 0, *audit_links.CHECKS))
    assert "broken_links" in {i["id"] for i in audit_links.extend(audit_checks.build(PROBE, crawl=crawl), crawl)["pages"]["issues"]}


def test_visitor_check_asks_for_links(monkeypatch):
    asked = {}
    monkeypatch.setattr(audit_crawl, "crawl", lambda *_a, **kw: asked.update(kw) or {})
    audit_service.run_crawl({})
    assert asked["detail"] is True and asked["missing"] is True
