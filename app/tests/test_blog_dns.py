"""Проверка DNS блога клиента (Issue #323): разбор сообщений DNS и правила проверки. Сети нет: транспорт подменен."""
import json
import socket
import struct

import pytest

from echo_api import blog_dns as d

IP = "159.194.252.11"
HOST = "blog.example.ru"
TOKEN = "a" * 32
TXT_HOST = "_echo-blog." + HOST


# ---- сборка ответов DNS для тестов ----


def name_bytes(name):
    return d.encode_name(name)


def rr_a(ip):
    return (1, socket.inet_pton(socket.AF_INET, ip))


def rr_aaaa(ip):
    return (28, socket.inet_pton(socket.AF_INET6, ip))


def rr_cname(target):
    return (5, name_bytes(target))


def rr_txt(*parts):
    return (16, b"".join(bytes([len(p)]) + p for p in parts))


def rr_caa(tag, value, flags=0):
    t = tag.encode()
    return (257, bytes([flags, len(t)]) + t + value.encode())


def reply(qid, name, rtype, records=(), rcode=0, tc=False, qr=True, owner_ptr=True):
    flags = (0x8180 if qr else 0x0180) | rcode | (0x0200 if tc else 0)
    out = struct.pack(">HHHHHH", qid, flags, 1, len(records), 0, 0)
    out += name_bytes(name) + struct.pack(">HH", d.TYPES[rtype], 1)
    for t, rdata in records:
        owner = b"\xc0\x0c" if owner_ptr else name_bytes(name)
        out += owner + struct.pack(">HHIH", t, 1, 60, len(rdata)) + rdata
    return out


def qid_of(query):
    return struct.unpack(">H", query[:2])[0]


class Net:
    """Подмена udp(server, payload, timeout): отвечает по таблице (имя, тип) -> функция(qid) или исключение."""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def __call__(self, server, payload, timeout):
        qid = qid_of(payload)
        name, pos = d._read_name(payload, 12)
        rtype = d._TYPE_NAMES[struct.unpack(">H", payload[pos:pos + 2])[0]]
        self.calls.append((server, name, rtype))
        item = self.table.get((server, name, rtype), self.table.get((None, name, rtype)))
        if item is None:
            return reply(qid, name, rtype, (), rcode=3)  # нет такого имени
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(qid)
        return reply(qid, name, rtype, item)


REAL_RESOLVER = d.Resolver


def resolver(table, servers=("1.1.1.1", "8.8.8.8"), tcp=None):
    net = Net(table)
    return REAL_RESOLVER(servers, udp=net, tcp=tcp or (lambda *a: (_ for _ in ()).throw(OSError("нет tcp"))),
                      rng=__import__("random").Random(7)), net


def good_table(**extra):
    t = {
        (None, HOST, "A"): [rr_a(IP)],
        (None, HOST, "AAAA"): [],
        (None, TXT_HOST, "TXT"): [rr_txt(("echo-blog-verify=" + TOKEN).encode())],
        (None, HOST, "CAA"): [],
        (None, "example.ru", "CAA"): [],
    }
    t.update(extra)
    return t


# ---- разбор сообщений ----


def test_encode_name_and_rejects():
    assert d.encode_name("Blog.Example.ru.") == b"\x04blog\x07example\x02ru\x00"
    for bad in ("", "a..b", "x" * 64 + ".ru", "блог.ru", ("a" * 60 + ".") * 5 + "ru"):
        with pytest.raises(d.DnsError):
            d.encode_name(bad)


def test_parse_each_record_type():
    q = 0x1234
    a = d.parse_response(reply(q, HOST, "A", [rr_a(IP), rr_a("10.0.0.1")]), q, HOST, "A")
    assert [r.value for r in a.records] == [IP, "10.0.0.1"] and a.rcode == 0
    a6 = d.parse_response(reply(q, HOST, "AAAA", [rr_aaaa("2001:db8::1")]), q, HOST, "AAAA")
    assert a6.records[0].value == "2001:db8::1"
    cn = d.parse_response(reply(q, HOST, "A", [rr_cname("target.example.org"), rr_a(IP)]), q, HOST, "A")
    assert [(r.rtype, r.value) for r in cn.records] == [("CNAME", "target.example.org"), ("A", IP)]
    txt = d.parse_response(reply(q, TXT_HOST, "TXT", [rr_txt(b"echo-blog-", b"verify=" + TOKEN.encode())]), q, TXT_HOST, "TXT")
    assert txt.records[0].value == "echo-blog-verify=" + TOKEN  # части строки склеиваются
    caa = d.parse_response(reply(q, HOST, "CAA", [rr_caa("issue", "letsencrypt.org; accounturi=x"), rr_caa("IODEF", "mailto:a@b")]),
                           q, HOST, "CAA")
    assert caa.records[0].value == (0, "issue", "letsencrypt.org; accounturi=x") and caa.records[1].value[1] == "iodef"


def test_parse_nxdomain_and_foreign_types():
    q = 5
    assert d.parse_response(reply(q, HOST, "A", (), rcode=3), q, HOST, "A") == d.Answer(3, ())
    # запись неизвестного типа (RRSIG, 46) пропускается, а не ломает разбор
    got = d.parse_response(reply(q, HOST, "A", [(46, b"\x00" * 10), rr_a(IP)]), q, HOST, "A")
    assert [r.value for r in got.records] == [IP]


@pytest.mark.parametrize("make", [
    lambda q: reply(q ^ 1, HOST, "A", [rr_a(IP)]),                          # чужой идентификатор
    lambda q: reply(q, "other.example.ru", "A", [rr_a(IP)]),                # ответ на другой вопрос
    lambda q: reply(q, HOST, "AAAA", [rr_a(IP)]),                           # ответ на другой тип
    lambda q: reply(q, HOST, "A", [rr_a(IP)], qr=False),         # это не ответ (QR=0)
    lambda q: reply(q, HOST, "A", [rr_a(IP)], rcode=2),                     # SERVFAIL
    lambda q: reply(q, HOST, "A", [rr_a(IP)], rcode=5),                     # REFUSED
    lambda q: reply(q, HOST, "A", [rr_a(IP)])[:20],                         # обрезан посреди
    lambda q: b"\x00" * 5,
    lambda q: reply(q, HOST, "A", [(1, b"\x01\x02\x03")]),                  # неверная длина A
    lambda q: reply(q, HOST, "A", [(28, b"\x01" * 4)]),                     # неверная длина AAAA
])
def test_parse_rejects_bad_replies(make):
    q = 99
    with pytest.raises(d.DnsError):
        d.parse_response(make(q), q, HOST, "A")


def test_compression_pointer_loops_and_forward_jumps_rejected():
    q = 7
    base = reply(q, HOST, "A", [rr_cname("x.example.org")])
    # указатель в имени цели CNAME на самого себя
    pos = base.rindex(b"\x01x") if b"\x01x" in base else None
    assert pos is not None
    loop = base[:pos] + struct.pack(">H", 0xC000 | pos) + base[pos + 2:]
    with pytest.raises(d.DnsError):
        d.parse_response(loop, q, HOST, "A")
    # указатель вперед запрещен
    fwd = bytearray(b"\x00" * 12 + b"\xc0\x20" + b"\x00" * 40)
    with pytest.raises(d.DnsError):
        d._read_name(bytes(fwd), 12)
    # длинная цепочка указателей назад
    chain = b"\x00" * 12 + b"\x00"
    for i in range(30):
        chain += struct.pack(">H", 0xC000 | (12 + 2 * i if i else 12))
    with pytest.raises(d.DnsError):
        d._read_name(chain, len(chain) - 2)


def test_too_many_records_rejected():
    q = 3
    recs = [rr_a("10.0.0.%d" % (i % 250)) for i in range(70)]
    with pytest.raises(d.DnsError):
        d.parse_response(reply(q, HOST, "A", recs), q, HOST, "A")


# ---- транспорт ----


def test_udp_truncated_falls_back_to_tcp():
    seen = []

    def tcp(server, payload, timeout):
        seen.append(server)
        return reply(qid_of(payload), HOST, "A", [rr_a(IP)])

    net = Net({(None, HOST, "A"): lambda q: reply(q, HOST, "A", (), tc=True)})
    r = REAL_RESOLVER(("1.1.1.1",), udp=net, tcp=tcp)
    got = r.lookup(HOST, "A")["1.1.1.1"]
    assert isinstance(got, d.Answer) and got.records[0].value == IP and seen == ["1.1.1.1"]


def test_network_errors_become_dns_errors_per_server():
    r, _ = resolver({("1.1.1.1", HOST, "A"): TimeoutError("t"), ("8.8.8.8", HOST, "A"): [rr_a(IP)]})
    got = r.lookup(HOST, "A")
    assert isinstance(got["1.1.1.1"], d.DnsError) and got["1.1.1.1"].code == "network"
    assert got["8.8.8.8"].records[0].value == IP


def test_each_query_uses_fresh_random_id():
    r, net = resolver(good_table())
    ids = set()
    orig = net.__call__

    def spy(server, payload, timeout):
        ids.add(qid_of(payload))
        return orig(server, payload, timeout)

    r._udp = spy
    for _ in range(5):
        r.lookup(HOST, "A")
    assert len(ids) > 3


# ---- правила проверки ----


def test_all_good():
    r, _ = resolver(good_table())
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.ownership is True and res.problems == [] and res.status == "ok"


def test_ownership_wrong_or_absent_token():
    r, _ = resolver(good_table(**{}))
    assert d.check_dns(HOST, IP, "b" * 32, r).ownership is False
    t = good_table()
    del t[(None, TXT_HOST, "TXT")]
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is False
    # токен как часть другого значения не считается
    t = good_table(**{})
    t[(None, TXT_HOST, "TXT")] = [rr_txt(("x echo-blog-verify=" + TOKEN).encode()), rr_txt(("echo-blog-verify=" + TOKEN + "0").encode())]
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is False


def test_ownership_none_when_resolvers_down_and_token_none_skips():
    t = {(s, TXT_HOST, "TXT"): TimeoutError("t") for s in ("1.1.1.1", "8.8.8.8")}
    t.update(good_table())
    t2 = {k: v for k, v in t.items() if k[0] is not None}
    t2.update({k: v for k, v in good_table().items() if k[2] != "TXT"})
    r, _ = resolver(t2)
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is None
    r, net = resolver(good_table())
    assert d.check_dns(HOST, IP, None, r).ownership is None
    assert not [c for c in net.calls if c[2] == "TXT"]


@pytest.mark.parametrize("a,problem", [
    ([], "a_missing"),
    ([rr_a("10.9.9.9")], "a_wrong"),
    ([rr_a(IP), rr_a("10.9.9.9")], "a_wrong"),
    ([rr_cname("blog.tilda.ws"), rr_a("10.9.9.9")], "cname_present"),
    ([rr_cname("proxy.example.org"), rr_a(IP)], "cname_present"),  # даже если адрес верный: завтра он сменится
])
def test_address_problems(a, problem):
    r, _ = resolver(good_table(**{}) | {(None, HOST, "A"): a})
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert problem in res.problems and res.status == "problem"


def test_aaaa_is_a_problem():
    r, _ = resolver(good_table() | {(None, HOST, "AAAA"): [rr_aaaa("2001:db8::5")]})
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["aaaa_present"]


def test_caa_rules_and_parent_climb():
    ok = ["letsencrypt.org", "letsencrypt.org; validationmethods=http-01", " LetsEncrypt.org "]
    bad = ["digicert.com", ";", "letsencrypt.org.evil.com", "evil.com; letsencrypt.org"]
    for v in ok:
        r, _ = resolver(good_table() | {(None, HOST, "CAA"): [rr_caa("issue", v)]})
        assert d.check_dns(HOST, IP, TOKEN, r).problems == [], v
    for v in bad:
        r, _ = resolver(good_table() | {(None, HOST, "CAA"): [rr_caa("issue", v)]})
        assert d.check_dns(HOST, IP, TOKEN, r).problems == ["caa_blocks"], v
    # у имени набора нет, у родителя запрещающий
    r, _ = resolver(good_table() | {(None, "example.ru", "CAA"): [rr_caa("issue", "digicert.com")]})
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["caa_blocks"]
    # набор у имени главнее набора у родителя
    r, _ = resolver(good_table() | {(None, HOST, "CAA"): [rr_caa("issue", "letsencrypt.org")],
                                    (None, "example.ru", "CAA"): [rr_caa("issue", "digicert.com")]})
    assert d.check_dns(HOST, IP, TOKEN, r).problems == []
    # только iodef и issuewild: на выпуск для обычного имени не влияют
    r, _ = resolver(good_table() | {(None, HOST, "CAA"): [rr_caa("iodef", "mailto:a@b.ru"), rr_caa("issuewild", ";")]})
    assert d.check_dns(HOST, IP, TOKEN, r).problems == []


def test_caa_never_queries_tld():
    r, net = resolver(good_table())
    d.check_dns(HOST, IP, TOKEN, r)
    asked = {c[1] for c in net.calls if c[2] == "CAA"}
    assert asked == {HOST, "example.ru"}


def test_problem_from_any_resolver_counts():
    t = good_table()
    t[("8.8.8.8", HOST, "AAAA")] = [rr_aaaa("2001:db8::7")]
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["aaaa_present"]


def test_no_data_is_not_ok():
    down = {(s, HOST, "A"): TimeoutError("t") for s in ("1.1.1.1", "8.8.8.8")}
    r, _ = resolver(good_table() | {(None, HOST, "A"): [rr_a(IP)]} | down)
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.problems is None and res.status is None
    # CAA недоступен: адрес проверен, но итог «нет данных», а не «в порядке»
    t = good_table() | {(s, HOST, "CAA"): TimeoutError("t") for s in ("1.1.1.1", "8.8.8.8")}
    r, _ = resolver(t)
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.status is None and res.ownership is True


def test_one_resolver_down_still_answers():
    t = good_table() | {("1.1.1.1", HOST, "A"): TimeoutError("t")}
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).status == "ok"


def test_cli_exit_codes(monkeypatch, capsys):
    for table, code, status in [(good_table(), 0, "ok"), (good_table() | {(None, HOST, "A"): []}, 1, "problem")]:
        r, _ = resolver(table)
        monkeypatch.setattr(d, "Resolver", lambda servers, r=r: r)
        assert d._main(["check", "--host", HOST, "--ip", IP]) == code
        assert json.loads(capsys.readouterr().out)["status"] == status
    down = {(s, HOST, "A"): TimeoutError("t") for s in ("1.1.1.1", "8.8.8.8")}
    r, _ = resolver(good_table() | down)
    monkeypatch.setattr(d, "Resolver", lambda servers: r)
    assert d._main(["check", "--host", HOST, "--ip", IP]) == 3
    assert json.loads(capsys.readouterr().out) == {"problems": None, "status": None}


def test_fuzz_parser_raises_only_dns_error():
    """Искаженные ответы (подмена, обрыв, мусор) дают только DnsError: другое исключение стало бы 500 в кабинете."""
    import random

    rng = random.Random(1)
    q = 1234
    cases = {
        "A": (HOST, reply(q, HOST, "A", [rr_a(IP), rr_cname("x.example.org")])),
        "CAA": (HOST, reply(q, HOST, "CAA", [rr_caa("issue", "letsencrypt.org")])),
        "TXT": (TXT_HOST, reply(q, TXT_HOST, "TXT", [rr_txt(b"abc", b"def")])),
        "AAAA": (HOST, reply(q, HOST, "AAAA", [rr_aaaa("2001:db8::1")])),
    }
    for _ in range(6000):
        rtype = rng.choice(list(cases))
        name, base = cases[rtype]
        b = bytearray(base)
        for _ in range(rng.randint(1, 6)):
            k = rng.random()
            if k < 0.6:
                b[rng.randrange(len(b))] = rng.randrange(256)
            elif k < 0.8:
                del b[rng.randrange(len(b)):]
            else:
                b[rng.randrange(len(b)):rng.randrange(len(b))] = bytes(rng.randrange(256) for _ in range(rng.randint(0, 5)))
            if not b:
                b = bytearray(b"\x00")
        try:
            d.parse_response(bytes(b), q, name, rtype)
        except d.DnsError:
            pass


def test_overlong_name_is_dns_error_not_crash():
    r, _ = resolver({})
    got = r.lookup(("a" * 60 + ".") * 4 + "example.ru", "A")
    assert all(isinstance(x, d.DnsError) and x.code == "bad_name" for x in got.values())
