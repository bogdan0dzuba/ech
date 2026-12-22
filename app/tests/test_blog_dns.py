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


def test_unknown_critical_caa_blocks_the_certificate():
    """Раунд 9 #1206: незнакомый критический тег обязывает центр отказать (RFC 8659, раздел 4.1)."""
    def got(*records, name=HOST, table=good_table):
        return d.check_dns(HOST, IP, TOKEN, resolver(table() | {(None, name, "CAA"): list(records)})[0]).problems

    ours = rr_caa("issue", "letsencrypt.org")
    for flags in (128, 1, 129):
        assert got(rr_caa("unknown", "restricted", flags)) == ["caa_critical"], flags
        assert got(ours, rr_caa("unknown", "restricted", flags)) == ["caa_critical"], flags  # разрешение не спасает
    assert got(rr_caa("unknown", "restricted", 128), name="example.ru") == ["caa_critical"]  # набор родителя
    assert got(rr_caa("unknown", "x", 128), rr_caa("issue", "digicert.com")) == ["caa_blocks", "caa_critical"]
    assert got(rr_caa("unknown", "restricted", 0)) == got(rr_caa("unknown", "restricted", 2)) == []
    for tag in ("issue", "issuewild", "iodef", "issuemail", "issuevmc"):  # эти центр знает
        assert got(ours, rr_caa(tag, "letsencrypt.org", 128)) == [], tag
    assert got(rr_caa("unknown", "restricted", 128), name=TARGET, table=cname_table) == ["target_caa_blocks"]
    assert got(rr_caa("unknown", "restricted", 128), name="example.ru", table=cname_table) == ["caa_critical"]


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


# ---- путь CNAME (Issue #497, решение 129) ----

TARGET = d.cname_target(TOKEN)
OTHER_TARGET = d.cname_target("c" * 32)
SERVERS = ("1.1.1.1", "8.8.8.8")


def cname_table(extra=None):
    """У клиента одна запись: host CNAME <токен>.b.echo-ai.tech; в нашей зоне подстановочный A; TXT нет."""
    t = {
        (None, HOST, "CNAME"): [rr_cname(TARGET)],
        (None, HOST, "A"): [rr_cname(TARGET), rr_a(IP)],
        (None, HOST, "AAAA"): [rr_cname(TARGET)],
        (None, TARGET, "CAA"): [],
        (None, "example.ru", "CAA"): [],
    }
    t.update(extra or {})
    return t


def reply_owned(qid, name, rtype, records):
    """Ответ, где у каждой записи свое имя-владелец: (владелец, тип, rdata)."""
    out = struct.pack(">HHHHHH", qid, 0x8180, 1, len(records), 0, 0)
    out += name_bytes(name) + struct.pack(">HH", d.TYPES[rtype], 1)
    for owner, t, rdata in records:
        out += name_bytes(owner) + struct.pack(">HHIH", t, 1, 60, len(rdata)) + rdata
    return out


def test_cname_target_shape_and_zone_check():
    assert d.cname_target(TOKEN) == "a" * 32 + ".b.echo-ai.tech"
    assert len(d.cname_target("f" * 32).split(".")[0]) == 32  # метка не длиннее 63 знаков
    for good in ("abc123.b.echo-ai.tech", TARGET):
        assert d.is_zone_target(good)
    for bad in ("b.echo-ai.tech", ".b.echo-ai.tech", "x.y.b.echo-ai.tech", "x.b.echo-ai.tech.evil.com", "evil.com",
                "x_y.b.echo-ai.tech", "x-y.b.echo-ai.tech", "x.echo-ai.tech", "", "a" * 64 + ".b.echo-ai.tech"):
        assert not d.is_zone_target(bad), bad


def test_parsed_records_carry_owner_and_owner_is_ignored_in_equality():
    q = 0x2222
    a = d.parse_response(reply_owned(q, HOST, "A", [(HOST, 5, name_bytes(TARGET)), (TARGET, 1, rr_a(IP)[1])]), q, HOST, "A")
    assert [(r.rtype, r.owner) for r in a.records] == [("CNAME", HOST), ("A", TARGET)]
    assert d.Record("A", IP) == d.Record("A", IP, "other.example")  # владелец не мешает сравнению в тестах


def test_cname_is_the_main_path_all_good():
    r, net = resolver(cname_table())
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert (res.ownership, res.problems, res.status) == (True, [], "ok")
    # CAA по RFC 8659: сначала цель CNAME, у host своего набора CAA быть не может, родители host только при пустом наборе цели
    assert {c[1] for c in net.calls if c[2] == "CAA"} == {TARGET, "example.ru"}


def test_cname_ownership_needs_exact_target_of_this_client():
    for target in (OTHER_TARGET, "a" * 32 + ".b.echo-ai.tech.evil.com", "a" * 31 + ".b.echo-ai.tech", TARGET + "x",
                   "x." + TARGET, "x" + TARGET):
        r, _ = resolver(cname_table({(None, HOST, "CNAME"): [rr_cname(target)], (None, HOST, "A"): [rr_cname(target), rr_a(IP)]}))
        res = d.check_dns(HOST, IP, TOKEN, r)
        assert res.ownership is False, target
        assert "cname_present" in res.problems, target  # чужая цель не годится и как адрес


def test_cname_ownership_with_any_resolver_showing_another_target_is_not_accepted():
    t = cname_table()
    t[("8.8.8.8", HOST, "CNAME")] = [rr_cname(OTHER_TARGET)]
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is False
    # один резолвер еще не видит запись, другой видит: подтверждается
    t = cname_table()
    t[("8.8.8.8", HOST, "CNAME")] = []
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is True


def test_cname_record_of_a_foreign_owner_in_answer_is_not_ownership():
    q_owner = "evil.example.org"

    def foreign(qid):
        return reply_owned(qid, HOST, "CNAME", [(q_owner, 5, name_bytes(TARGET))])

    r, _ = resolver(cname_table({(None, HOST, "CNAME"): foreign}))
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is False


def test_ownership_none_when_cname_question_unanswered():
    t = {k: v for k, v in cname_table().items() if k[2] != "CNAME"}
    t.update({(s, HOST, "CNAME"): TimeoutError("t") for s in SERVERS})
    r, _ = resolver(t)
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.ownership is None  # TXT ответили «нет», но про CNAME данных нет: это не «записи нет»
    # оба вопроса без ответа
    t.update({(s, TXT_HOST, "TXT"): TimeoutError("t") for s in SERVERS})
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is None


def test_txt_still_confirms_without_asking_cname():
    r, net = resolver(good_table())
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is True
    assert not [c for c in net.calls if c[2] == "CNAME"]


def test_txt_confirms_but_foreign_cname_stays_a_problem():
    t = good_table() | {(None, HOST, "A"): [rr_cname(OTHER_TARGET), rr_a(IP)]}
    r, _ = resolver(t)
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.ownership is True and res.problems == ["cname_present"]


def test_cname_chains_and_foreign_owner_in_address_answer_are_problems():
    r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(TARGET), rr_cname("x.example.org"), rr_a(IP)]}))
    assert "cname_present" in d.check_dns(HOST, IP, TOKEN, r).problems
    r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(TARGET), rr_cname(TARGET), rr_a(IP)]}))
    assert "cname_present" in d.check_dns(HOST, IP, TOKEN, r).problems  # две записи вместо одной

    def foreign(qid):
        return reply_owned(qid, HOST, "A", [("evil.example.org", 5, name_bytes(TARGET)), (TARGET, 1, rr_a(IP)[1])])

    r, _ = resolver(cname_table({(None, HOST, "A"): foreign}))
    assert "cname_present" in d.check_dns(HOST, IP, TOKEN, r).problems
    r, _ = resolver(cname_table({(None, HOST, "AAAA"): [rr_cname("x.example.org")]}))
    assert "cname_present" in d.check_dns(HOST, IP, TOKEN, r).problems


def test_cname_to_our_zone_without_address_is_our_side_problem_not_clients():
    r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(TARGET)]}))
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.ownership is True and res.problems == ["cname_target_missing"]
    # подстановочная запись нашей зоны ведет не на наш адрес (адрес сервера сменили, зону нет): тоже наша сторона
    r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(TARGET), rr_a("10.9.9.9")]}))
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["cname_target_wrong"]
    r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(TARGET), rr_a(IP), rr_a("10.9.9.9")]}))
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["cname_target_wrong"]
    # без CNAME неверный адрес остается ошибкой клиента
    r, _ = resolver(good_table() | {(None, HOST, "A"): [rr_a("10.9.9.9")]})
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["a_wrong"]


def test_cname_target_with_aaaa_is_a_problem():
    r, _ = resolver(cname_table({(None, HOST, "AAAA"): [rr_cname(TARGET), rr_aaaa("2001:db8::7")]}))
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["aaaa_present"]


def test_cname_caa_follows_rfc8659_target_first_and_parents_of_target_never():
    asked = lambda net: {c[1] for c in net.calls if c[2] == "CAA"}  # noqa: E731
    # набор у цели разрешает: родители host не смотрятся, даже если они запрещают
    r, net = resolver(cname_table({(None, TARGET, "CAA"): [rr_caa("issue", "letsencrypt.org")],
                                     (None, "example.ru", "CAA"): [rr_caa("issue", "digicert.com")]}))
    assert d.check_dns(HOST, IP, TOKEN, r).problems == []
    assert asked(net) == {TARGET}
    # набор у цели запрещает: проблема нашей стороны, не клиента
    r, _ = resolver(cname_table({(None, TARGET, "CAA"): [rr_caa("issue", "digicert.com")]}))
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["target_caa_blocks"]
    # у цели набора нет: решают родители имени host
    r, net = resolver(cname_table({(None, "example.ru", "CAA"): [rr_caa("issue", "digicert.com")]}))
    assert d.check_dns(HOST, IP, TOKEN, r).problems == ["caa_blocks"]
    assert asked(net) == {TARGET, "example.ru"}
    # родители цели (b.echo-ai.tech, echo-ai.tech) не спрашиваются ни при каких ответах
    assert not {n for n in asked(net) if n.endswith("echo-ai.tech") and n != TARGET}


def test_cname_caa_unanswered_is_no_data_not_ok():
    t = {k: v for k, v in cname_table().items() if k[2] != "CAA" or k[1] != TARGET}
    t.update({(s, TARGET, "CAA"): TimeoutError("t") for s in SERVERS})
    r, _ = resolver(t)
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.status is None and res.problems is None and res.ownership is True


def test_address_problem_is_not_lost_when_caa_is_silent():
    """Решение 1403: записи A нет, а запрос CAA не ответил: клиенту все равно говорим, что записи нет."""
    silent = {(s, name, "CAA"): TimeoutError("t") for s in SERVERS for name in (HOST, "example.ru")}
    t = {k: v for k, v in good_table().items() if k[2] != "CAA"} | silent
    r, _ = resolver(t)
    assert d.check_dns(HOST, IP, TOKEN, r).problems is None  # адрес верный: нет данных, а не «в порядке»
    r, _ = resolver(t | {(None, HOST, "A"): []})
    res = d.check_dns(HOST, IP, TOKEN, r)
    assert res.status == "problem" and "a_missing" in res.problems


def test_delivery_check_without_token_accepts_one_hop_into_our_zone_only():
    r, net = resolver(cname_table())
    res = d.check_dns(HOST, IP, None, r)
    assert (res.ownership, res.problems) == (None, [])
    assert not [c for c in net.calls if c[2] in ("TXT", "CNAME")]  # владение при доставке не спрашивается
    r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(OTHER_TARGET), rr_a(IP)],
                                   (None, OTHER_TARGET, "CAA"): []}))
    assert d.check_dns(HOST, IP, None, r).problems == []  # любая цель нашей зоны: владение уже подтверждено кабинетом
    for target in ("evil.example.org", "x.y.b.echo-ai.tech", "b.echo-ai.tech", "x.echo-ai.tech"):
        r, _ = resolver(cname_table({(None, HOST, "A"): [rr_cname(target), rr_a(IP)]}))
        assert "cname_present" in d.check_dns(HOST, IP, None, r).problems, target


def test_cli_accepts_client_with_cname_and_refuses_foreign_cname(monkeypatch, capsys):
    """blog-deliver.sh спрашивает без токена: одна запись CNAME в нашу зону проходит, чужая цель нет (код 1)."""
    for table, code, status in [
        (cname_table(), 0, "ok"),
        (cname_table({(None, HOST, "A"): [rr_cname("evil.example.org"), rr_a(IP)]}), 1, "problem"),
    ]:
        r, _ = resolver(table)
        monkeypatch.setattr(d, "Resolver", lambda servers, r=r: r)
        assert d._main(["check", "--host", HOST, "--ip", IP]) == code
        assert json.loads(capsys.readouterr().out)["status"] == status


def test_root_owner_dot_in_label_and_newline_do_not_pass():
    # запись, чей владелец корень, не запись имени блога
    r, _ = resolver(cname_table({(None, HOST, "CNAME"): _reply_root_owner}))
    assert d.check_dns(HOST, IP, TOKEN, r).ownership is False
    # точка внутри метки не становится границей меток
    q = 0x3333
    label = b"a" * 32 + b".b"
    rdata = bytes([len(label)]) + label + b"\x07echo-ai\x04tech\x00"
    data = reply_owned(q, HOST, "CNAME", [(HOST, 5, rdata)])
    with pytest.raises(d.DnsError):
        d.parse_response(data, q, HOST, "CNAME")
    assert not d.is_zone_target("abc\n.b.echo-ai.tech")


def _reply_root_owner(qid):
    out = struct.pack(">HHHHHH", qid, 0x8180, 1, 1, 0, 0)
    out += name_bytes(HOST) + struct.pack(">HH", d.TYPES["CNAME"], 1)
    rdata = name_bytes(TARGET)
    return out + b"\x00" + struct.pack(">HHIH", 5, 1, 60, len(rdata)) + rdata
