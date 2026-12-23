"""Держатель NS домена и запись Domain Connect (Issue #496). Сети нет: резолвер подменен, живых запросов нет."""
import random

import pytest
from test_blog_dns import Net, name_bytes, reply, rr_a, rr_cname

from echo_api import blog_dns as d
from echo_api import domain_info as di

SERVERS = ("1.1.1.1", "8.8.8.8")


def rr_ns(target):
    return (2, name_bytes(target))


def ns_records(*names):
    return [d.Record("NS", n) for n in names]


class FakeDns:
    """lookup(name, rtype) как у blog_dns.Resolver. table[(имя, тип)]: список Record, "timeout" (резолверы молчат);
    нет в таблице: NXDOMAIN."""

    def __init__(self, table=None, servers=SERVERS):
        self.table = table or {}
        self.servers = servers
        self.calls = []

    def lookup(self, name, rtype):
        self.calls.append((name, rtype))
        item = self.table.get((name, rtype))
        if item == "timeout":
            return {s: d.DnsError("network") for s in self.servers}
        if item is None:
            return {s: d.Answer(3, ()) for s in self.servers}
        return {s: d.Answer(0, tuple(item)) for s in self.servers}


def run(table, host="example.ru"):
    dns = FakeDns(table)
    return di.discover(host, di.Lookup(dns)), dns


BEGET = ns_records("ns1.beget.com", "ns2.beget.com")


# ---- таблица: точные имена, суффиксы, подделки ----


@pytest.mark.parametrize("names,provider", [
    (("ns1.beget.com", "ns2.beget.com"), "beget"),
    (("ns1.beget.pro", "ns2.beget.pro"), "beget"),
    # все шесть ставит кнопка «Делегировать NS Beget»
    (("ns1.beget.com", "ns1.beget.pro", "ns1.beget.ru", "ns2.beget.com", "ns2.beget.pro", "ns2.beget.ru"), "beget"),
    (("ns1.timeweb.ru", "ns2.timeweb.ru", "ns3.timeweb.org", "ns4.timeweb.org"), "timeweb"),
    (("ns1.reg.ru", "ns2.reg.ru"), "regru"),
    (("ns1.hosting.reg.ru", "ns2.hosting.reg.ru"), "regru_hosting"),
    (("a.ns.selectel.ru", "b.ns.selectel.ru", "c.ns.selectel.ru", "d.ns.selectel.ru"), "selectel"),
    (("dns1.yandex.net", "dns2.yandex.net"), "yandex360"),
    (("bob.ns.cloudflare.com", "lia.ns.cloudflare.com"), "cloudflare"),
    (("a.foundationdns.com", "b.foundationdns.net", "c.foundationdns.org"), "cloudflare"),
])
def test_known_providers(names, provider):
    assert di.classify(list(names)) == (provider, False)


def test_selectel_legacy_rules_are_marked():
    legacy = {rule.name for rule in di.NS_TABLE if rule.legacy}
    assert legacy == {"ns1.selectel.ru", "ns2.selectel.ru", "ns3.selectel.ru", "ns4.selectel.ru"}


def test_every_table_rule_has_check_date_and_source():
    for rule in di.NS_TABLE:
        assert rule.checked == ("2026-12-23" if rule.name.endswith(".beget.ru") else "2026-12-15")
        assert rule.source.startswith("https://")
        assert rule.provider in di.PROVIDERS


def test_case_and_trailing_dot_are_normalized():
    assert di.normalize_ns("NS1.Beget.COM.") == "ns1.beget.com"
    assert di.normalize_ns("  ns2.beget.com  ") == "ns2.beget.com"
    assert di.normalize_ns("") is None and di.normalize_ns(None) is None
    assert di.normalize_ns("bad name.ru") is None and di.normalize_ns("a" * 300 + ".ru") is None
    table = {("example.ru", "NS"): ns_records("NS1.BEGET.COM.", "Ns2.Beget.Com")}
    view, _ = run(table)
    assert view["provider"] == "beget" and view["ns"] == ["ns1.beget.com", "ns2.beget.com"]


@pytest.mark.parametrize("fake", [
    "evilbeget.com", "ns1.evilbeget.com", "beget.com.evil.ru", "ns1.beget.com.evil.ru", "xns1.beget.com",
    "ns1.beget.com.", "ns3.beget.com", "ns3.beget.ru", "ns1.beget.ru.evil.com",
    "ns1.timeweb.com", "ns5.timeweb.org", "ns1.reg.ru.evil.com", "ns3.reg.ru", "e.ns.selectel.ru", "ns5.selectel.ru",
    "dns3.yandex.net", "dns1.yandex.net.evil.ru", "ns.cloudflare.com", "evil-ns.cloudflare.com",
    "ns.cloudflare.com.evil.ru", "foundationdns.com", "xfoundationdns.com", "bob.ns.cloudflare.org",
])
def test_lookalikes_are_not_providers(fake):
    name = di.normalize_ns(fake)
    if fake == "ns1.beget.com.":  # точка на конце снимается: это настоящий Beget
        assert di.match_ns(name).provider == "beget"
        return
    assert di.match_ns(name) is None
    assert di.classify([name]) == ("unknown", False)


def test_selectel_old_servers_are_legacy():
    assert di.classify(["ns1.selectel.ru", "ns2.selectel.ru"]) == ("selectel", True)
    assert di.classify(["a.ns.selectel.ru", "ns1.selectel.ru"]) == ("selectel", True)
    assert di.classify(["a.ns.selectel.ru", "b.ns.selectel.ru"]) == ("selectel", False)


def test_nic_ru_is_not_classified_but_ns_are_returned():
    table = {("example.ru", "NS"): ns_records("ns3-l2.nic.ru.", "ns4-l2.nic.ru", "ns8.nic.ru")}
    view, _ = run(table)
    assert view["provider"] == "unknown"  # не по всему *.nic.ru без проверки
    assert view["ns"] == ["ns3-l2.nic.ru", "ns4-l2.nic.ru", "ns8.nic.ru"]
    assert view["zone"] == "example.ru"


def test_mixed_or_partly_unknown_ns_are_unknown():
    assert di.classify(["ns1.beget.com", "ns1.reg.ru"]) == ("unknown", False)
    assert di.classify(["ns1.beget.com", "ns.mydns.example"]) == ("unknown", False)
    assert di.classify(["ns1.reg.ru", "ns1.hosting.reg.ru"]) == ("unknown", False)  # разные продукты не смешиваем
    assert di.classify([]) == ("no_data", False)


# ---- зона: сам домен, поддомен, пределы ----


def test_apex_domain_one_lookup_for_ns():
    view, dns = run({("example.ru", "NS"): BEGET})
    assert view["provider"] == "beget" and view["zone"] == "example.ru" and view["reason"] is None
    assert dns.calls[0] == ("example.ru", "NS")


def test_subdomain_uses_nearest_ancestor_zone():
    table = {("shop.example.ru", "NS"): [], ("example.ru", "NS"): BEGET}
    view, dns = run(table, host="shop.example.ru")
    assert view["provider"] == "beget" and view["zone"] == "example.ru"
    assert [c for c in dns.calls if c[1] == "NS"] == [("shop.example.ru", "NS"), ("example.ru", "NS")]


def test_alias_answer_is_not_a_zone():
    """www CNAME на чужой сервис: NS пришли бы от чужой зоны (cname.vercel.example), это не NS нашего домена."""
    table = {("shop.example.ru", "NS"): [d.Record("CNAME", "x.shop-host.com")] + ns_records("ns1.reg.ru", "ns2.reg.ru"),
             ("example.ru", "NS"): BEGET}
    view, _ = run(table, host="shop.example.ru")
    assert view["provider"] == "beget" and view["zone"] == "example.ru"


def test_at_most_four_steps_and_never_a_single_label():
    dns = FakeDns({})
    zone, ns, reason = di.find_zone("a.b.c.d.e.example.ru", di.Lookup(dns))
    assert (zone, ns, reason) == (None, [], "zone_step_limit")  # уперлись в предел: это не «зоны нет»
    assert [c[0] for c in dns.calls] == ["a.b.c.d.e.example.ru", "b.c.d.e.example.ru", "c.d.e.example.ru", "d.e.example.ru"]
    dns = FakeDns({})
    di.find_zone("example.ru", di.Lookup(dns))
    assert [c[0] for c in dns.calls] == ["example.ru"]  # ru не спрашиваем
    dns = FakeDns({})
    # все имена до зоны из одной метки проверены и пусты: зоны нет (шагов хватило ровно)
    assert di.find_zone("c.d.example.ru", di.Lookup(dns))[2] == "zone_not_found"
    assert [c[0] for c in dns.calls] == ["c.d.example.ru", "d.example.ru", "example.ru"]
    dns = FakeDns({})
    assert di.find_zone("localhost", di.Lookup(dns))[2] == "zone_not_found" and dns.calls == []


def test_compound_zone_is_not_guessed():
    # домена example.co.uk нет, ближайшее имя с NS это co.uk: зону целиком за домен клиента не выдаем
    view, _ = run({("co.uk", "NS"): ns_records("nsa.nic.uk")}, host="shop.example.co.uk")
    assert view["provider"] == "no_data" and view["reason"] == "compound_zone" and view["ns"] == []
    assert view["domain_connect"] == {"status": "no_data", "value": None}
    view, _ = run({("com.ru", "NS"): BEGET}, host="example.com.ru")
    assert view["provider"] == "no_data" and view["reason"] == "compound_zone"
    view, _ = run({("pp.ru", "NS"): BEGET}, host="example.pp.ru")  # явные составные зоны РФ
    assert view["provider"] == "no_data" and view["reason"] == "compound_zone"
    for zone in ("spb.ru", "msk.ru"):
        view, _ = run({(zone, "NS"): BEGET}, host="shop.example." + zone)
        assert view["reason"] == "compound_zone", zone
    # а настоящий домен второго уровня внутри составной зоны определяется
    view, _ = run({("example.co.uk", "NS"): BEGET}, host="example.co.uk")
    assert view["provider"] == "beget" and view["zone"] == "example.co.uk"


def test_timeout_is_no_data_not_unknown_and_stops_further_questions():
    view, dns = run({("example.ru", "NS"): "timeout"})
    assert view["provider"] == "no_data" and view["reason"] == "dns_unavailable" and view["ns"] == []
    assert view["domain_connect"] == {"status": "no_data", "value": None}
    assert dns.calls == [("example.ru", "NS")]  # молчащий DNS не долбим


def test_empty_answers_are_zone_not_found_not_provider():
    view, _ = run({("example.ru", "NS"): []})
    assert view["provider"] == "no_data" and view["reason"] == "zone_not_found"


def test_one_resolver_down_other_answers():
    class Half(FakeDns):
        def lookup(self, name, rtype):
            return {"1.1.1.1": d.DnsError("network"), "8.8.8.8": d.Answer(0, tuple(BEGET))}

    view = di.discover("example.ru", di.Lookup(Half()))
    assert view["provider"] == "beget"


def test_resolver_exception_is_no_data():
    class Broken:
        def lookup(self, name, rtype):
            raise RuntimeError("boom")

    view = di.discover("example.ru", di.Lookup(Broken()))
    assert view["provider"] == "no_data" and view["reason"] == "dns_unavailable"


class SpendingDns(FakeDns):
    """Клиент DNS, у которого каждый вопрос занимает `cost` секунд на подменных часах (молчащие резолверы). Атрибуты
    timeout и servers как у blog_dns.Resolver: наихудший вопрос занимает timeout на каждый из 4 обменов."""

    def __init__(self, now, table=None, cost=None, timeout=2.0):
        super().__init__(table)
        self.now, self.cost, self.timeout, self.seen = now, cost, timeout, []

    def lookup(self, name, rtype):
        self.seen.append(self.timeout)
        self.now[0] += self.cost if self.cost is not None else self.timeout * 4
        return super().lookup(name, rtype)


def test_dns_budget_is_spent_time_and_reserve_is_kept_for_blog_subdomain():
    now = [0.0]
    dns = SpendingDns(now, cost=3.0)
    lookup = di.Lookup(dns, clock=lambda: now[0], budget=8.0, reserve=2.0)
    zone, ns, reason = di.find_zone("a.b.example.ru", lookup)
    assert reason == "dns_unavailable" and len(dns.calls) == 2  # 3 + 3 = 6 секунд: зоне больше нельзя
    assert lookup.query("blog.example.ru", "A", reserved=True) is not None  # а поддомену осталось 2 секунды
    assert lookup.query("blog.example.ru", "A", reserved=True) is None  # бюджет кончился, больше вопросов нет


def test_wall_clock_without_questions_does_not_spend_dns_budget():
    now = [0.0]
    dns = FakeDns({("example.ru", "NS"): BEGET})
    lookup = di.Lookup(dns, clock=lambda: now[0], budget=5.0)
    now[0] = 600.0  # проба сайта шла долго: к DNS это не относится
    assert di.discover("example.ru", lookup)["provider"] == "beget"


def test_total_dns_time_never_exceeds_budget_even_when_resolvers_are_silent():
    """Зона определилась быстро, остальные вопросы идут в пустоту: зона, _domainconnect и поддомен вместе не больше 8 с,
    поддомену достается не меньше 2 с."""
    now = [0.0]

    class Mixed(SpendingDns):
        def lookup(self, name, rtype):
            if rtype == "NS":
                self.cost = 0.5
                return super().lookup(name, rtype)
            self.cost = None
            self.calls.append((name, rtype))
            self.seen.append(self.timeout)
            self.now[0] += self.timeout * 4
            return {s: d.DnsError("network") for s in self.servers}

    dns = Mixed(now, {("example.ru", "NS"): BEGET})
    discovery = di.Discovery("example.ru", dns, clock=lambda: now[0])
    assert discovery.domain["provider"] == "beget"
    assert discovery.domain["domain_connect"]["status"] == "no_data"
    assert now[0] <= di.DNS_BUDGET - di.DNS_RESERVE + 1e-9  # зона и _domainconnect оставили резерв
    assert discovery.blog_subdomain() == ("no_data", None)
    assert ("blog.example.ru", "A") in dns.calls  # поддомен проверялся
    assert now[0] <= di.DNS_BUDGET + 1e-9
    assert now[0] >= di.DNS_BUDGET - 1e-9  # и получил весь резерв
    assert dns.seen[-1] >= di.DNS_RESERVE / 4 - 1e-9  # предел обмена у поддомена: не меньше четверти резерва


def test_blog_subdomain_after_slow_site_still_checked():
    """Сайт скачивался долго: поддомен все равно проверяется, а не получает «время вышло»."""
    now = [0.0]
    dns = FakeDns({("example.ru", "NS"): BEGET, ("blog.example.ru", "A"): [d.Record("A", "93.184.216.34")]})
    discovery = di.Discovery("example.ru", dns, clock=lambda: now[0])
    now[0] = 30.0  # проба сайта заняла 30 секунд
    assert discovery.blog_subdomain() == ("found", "https://blog.example.ru/")
    assert ("blog.example.ru", "A") in dns.calls


def test_one_question_never_exceeds_remaining_budget():
    now = [0.0]
    dns = SpendingDns(now, {("example.ru", "NS"): BEGET}, timeout=2.0)
    lookup = di.Lookup(dns, clock=lambda: now[0], budget=8.0, reserve=0.0)
    lookup.query("example.ru", "NS")
    assert dns.seen[-1] == 2.0  # запаса хватает: обычный предел
    assert now[0] == 8.0  # наихудший вопрос занял весь бюджет (4 обмена по 2 с)
    assert lookup.query("example.ru", "NS") is None  # бюджет кончился
    now[0], lookup.spent = 0.0, 6.0  # осталось 2 секунды на 4 обмена
    lookup.query("example.ru", "NS")
    assert dns.seen[-1] <= 0.5 + 1e-9
    assert now[0] <= 2.0 + 1e-9
    lookup.spent = 7.99
    lookup.query("example.ru", "NS")
    assert dns.seen[-1] == 0.05  # нижняя граница: не ноль и не отрицательный
    assert dns.timeout != 2.0 and lookup.base_timeout == 2.0  # исходный предел запомнен, в вопросы идет остаток


def test_real_resolver_timeout_is_bounded_per_exchange():
    seen = []
    now = [0.0]

    def udp(server, payload, timeout):
        seen.append(timeout)
        now[0] += timeout
        raise OSError("нет ответа")

    resolver = d.Resolver(SERVERS, timeout=2.0, udp=udp, tcp=udp, rng=random.Random(1))
    lookup = di.Lookup(resolver, clock=lambda: now[0], budget=1.0, reserve=0.0)
    assert lookup.query("example.ru", "NS") is None
    assert seen and max(seen) <= 0.25 + 1e-9  # 1 с на 4 обмена
    assert now[0] <= 1.0 + 1e-9


# ---- _domainconnect ----


def txt(*values):
    return [d.Record("TXT", v) for v in values]


def test_domain_connect_found_missing_and_no_data():
    base = {("example.ru", "NS"): BEGET}
    view, dns = run(base | {("_domainconnect.example.ru", "TXT"): txt("Api.DomainConnect.Example.com")})
    assert view["domain_connect"] == {"status": "found", "value": "api.domainconnect.example.com"}
    assert ("_domainconnect.example.ru", "TXT") in dns.calls
    view, _ = run(base)
    assert view["domain_connect"] == {"status": "not_found", "value": None}
    view, _ = run(base | {("_domainconnect.example.ru", "TXT"): "timeout"})
    assert view["domain_connect"] == {"status": "no_data", "value": None}
    assert view["provider"] == "beget"  # сбой одной проверки не стирает остальное


def test_domain_connect_uses_the_zone_not_the_subdomain():
    table = {("example.ru", "NS"): BEGET, ("_domainconnect.example.ru", "TXT"): txt("dc.example.com/v2")}
    view, dns = run(table, host="shop.example.ru")
    assert view["domain_connect"] == {"status": "found", "value": "dc.example.com/v2"}
    assert ("_domainconnect.shop.example.ru", "TXT") not in dns.calls


@pytest.mark.parametrize("junk", ["", "v=spf1 -all", "http://evil.example/x", "<script>", "a" * 300 + ".com", "127.0.0.1 x"])
def test_domain_connect_junk_value_is_not_found(junk):
    table = {("example.ru", "NS"): BEGET, ("_domainconnect.example.ru", "TXT"): txt(junk)}
    view, _ = run(table)
    assert view["domain_connect"] == {"status": "not_found", "value": None}


def test_domain_connect_value_is_never_requested():
    """Значение это узел чужого сервиса: его только записываем, DNS-вопросов к нему нет."""
    table = {("example.ru", "NS"): BEGET, ("_domainconnect.example.ru", "TXT"): txt("api.dc.example.com")}
    _, dns = run(table)
    assert all("dc.example.com" not in name for name, _ in dns.calls)


# ---- настоящие сообщения DNS (разбор NS на проводе) ----


def wire(table, servers=SERVERS):
    net = Net(table)
    return d.Resolver(servers, udp=net, tcp=lambda *a: (_ for _ in ()).throw(OSError("нет tcp")),
                      rng=random.Random(3)), net


def test_ns_records_parse_from_wire():
    resolver, net = wire({(None, "example.ru", "NS"): [rr_ns("NS1.Beget.com"), rr_ns("ns2.beget.com")]})
    view = di.discover("example.ru", di.Lookup(resolver))
    assert view["provider"] == "beget" and view["ns"] == ["ns1.beget.com", "ns2.beget.com"]
    assert ("1.1.1.1", "example.ru", "NS") in net.calls


def test_wire_truncated_answer_retries_over_tcp():
    from test_blog_dns import qid_of

    def tcp(server, payload, timeout):
        return reply(qid_of(payload), "example.ru", "NS", [rr_ns("ns1.reg.ru"), rr_ns("ns2.reg.ru")])

    net = Net({(None, "example.ru", "NS"): lambda qid: reply(qid, "example.ru", "NS", [], tc=True)})
    resolver = d.Resolver(("1.1.1.1",), udp=net, tcp=tcp, rng=random.Random(5))
    assert di.discover("example.ru", di.Lookup(resolver))["provider"] == "regru"


def test_wire_timeout_on_every_resolver_is_no_data():
    resolver, _ = wire({(None, "example.ru", "NS"): TimeoutError("нет ответа")})
    view = di.discover("example.ru", di.Lookup(resolver))
    assert view["provider"] == "no_data" and view["reason"] == "dns_unavailable"


def test_wire_cname_in_answer_is_not_zone():
    resolver, _ = wire({(None, "www.example.ru", "NS"): [rr_cname("example.ru"), rr_ns("ns1.reg.ru")],
                        (None, "example.ru", "NS"): [rr_ns("ns1.beget.com"), rr_ns("ns2.beget.com")]})
    assert di.discover("www.example.ru", di.Lookup(resolver))["provider"] == "beget"


def test_wire_wrong_question_answer_is_dropped():
    wrong = lambda qid: reply(qid, "other.ru", "NS", [rr_ns("ns1.beget.com")])  # noqa: E731 - ответ на чужой вопрос
    resolver, _ = wire({(None, "example.ru", "NS"): wrong})
    assert di.discover("example.ru", di.Lookup(resolver))["provider"] == "no_data"


def test_a_records_still_parse_with_ns_type_added():
    resolver, _ = wire({(None, "blog.example.ru", "A"): [rr_a("1.2.3.4")]})
    got = resolver.lookup("blog.example.ru", "A")["1.1.1.1"]
    assert [r.value for r in got.records] == ["1.2.3.4"]


# ---- поддомен blog ----


def sub(table, host="example.ru"):
    table = {("example.ru", "NS"): BEGET} | table
    dns = FakeDns(table)
    discovery = di.Discovery(host, dns)
    return discovery, dns


def test_blog_subdomain_found_none_and_no_data():
    a = [d.Record("A", "93.184.216.34")]
    discovery, dns = sub({("blog.example.ru", "A"): a})
    assert discovery.blog_subdomain() == ("found", "https://blog.example.ru/")
    discovery, _ = sub({})
    assert discovery.blog_subdomain() == ("none", None)
    discovery, _ = sub({("blog.example.ru", "A"): "timeout"})
    assert discovery.blog_subdomain() == ("no_data", None)
    discovery, _ = sub({("blog.example.ru", "A"): [d.Record("CNAME", "x.example.net")]})  # адреса нет: не блог
    assert discovery.blog_subdomain() == ("none", None)


def test_blog_subdomain_with_wildcard_proves_nothing():
    class Wild(FakeDns):
        def lookup(self, name, rtype):
            if rtype == "A" and name.endswith(".example.ru"):
                return {s: d.Answer(0, (d.Record("A", "93.184.216.34"),)) for s in self.servers}
            return super().lookup(name, rtype)

    discovery = di.Discovery("example.ru", Wild({("example.ru", "NS"): BEGET}))
    assert discovery.blog_subdomain() == ("no_data", None)


def test_blog_subdomain_skipped_when_dns_is_down():
    dns = FakeDns({("example.ru", "NS"): "timeout"})
    discovery = di.Discovery("www.example.ru", dns)
    assert discovery.host == "example.ru"
    assert discovery.blog_subdomain() == ("no_data", None)
    assert all(c[0] != "blog.example.ru" for c in dns.calls)


def test_blog_subdomain_is_checked_for_the_site_host_not_for_the_zone():
    """Сайт на поддомене чужой зоны: blog.<зона> это блог платформы, клиенту его не показываем."""
    a = [d.Record("A", "93.184.216.34")]
    discovery, dns = sub({("shop.example.ru", "NS"): [], ("blog.example.ru", "A"): a}, host="shop.example.ru")
    assert discovery.domain["zone"] == "example.ru"
    assert discovery.blog_subdomain() == ("none", None)  # blog.shop.example.ru нет
    assert ("blog.example.ru", "A") not in dns.calls and ("blog.shop.example.ru", "A") in dns.calls
    discovery, _ = sub({("shop.example.ru", "NS"): [], ("blog.shop.example.ru", "A"): a}, host="shop.example.ru")
    assert discovery.blog_subdomain() == ("found", "https://blog.shop.example.ru/")


def test_site_on_platform_subdomain_does_not_get_platform_blog():
    a = [d.Record("A", "1.2.3.4")]
    table = {("client.tilda.ws", "NS"): [], ("tilda.ws", "NS"): ns_records("ns1.platform.example"),
             ("blog.tilda.ws", "A"): a}
    dns = FakeDns(table)
    discovery = di.Discovery("client.tilda.ws", dns)
    assert discovery.blog_subdomain() == ("none", None)
    assert ("blog.tilda.ws", "A") not in dns.calls


def test_blog_subdomain_of_www_site_is_checked_for_the_domain():
    a = [d.Record("A", "93.184.216.34")]
    discovery, _ = sub({("blog.example.ru", "A"): a}, host="www.example.ru")
    assert discovery.blog_subdomain() == ("found", "https://blog.example.ru/")


# ---- вид для кабинета ----


def test_clean_view_validates_and_defaults_to_no_data():
    empty = {"provider": "no_data", "ns": [], "zone": None, "legacy": False, "reason": None,
             "domain_connect": {"status": "no_data", "value": None}}
    assert di.clean_view(None) == empty and di.clean_view("x") == empty and di.clean_view({}) == empty
    view = di.clean_view({"provider": "evil", "ns": ["NS1.reg.ru.", "<b>", 5], "zone": "bad zone", "legacy": "yes",
                          "reason": "<script>", "domain_connect": {"status": "found", "value": "http://x"}})
    assert view == {"provider": "no_data", "ns": ["ns1.reg.ru"], "zone": None, "legacy": False, "reason": None,
                    "domain_connect": {"status": "no_data", "value": None}}
    good = {"provider": "selectel", "ns": ["ns1.selectel.ru"], "zone": "example.ru", "legacy": True,
            "reason": None, "domain_connect": {"status": "found", "value": "api.example.com"}}
    assert di.clean_view(good) == good
    assert di.clean_view(dict(good, provider="beget"))["legacy"] is False  # legacy только у Selectel


def test_clean_view_keeps_known_reasons_only():
    for reason in ("dns_unavailable", "zone_not_found", "zone_step_limit", "compound_zone"):
        assert di.clean_view({"provider": "no_data", "reason": reason})["reason"] == reason
    assert di.clean_view({"provider": "no_data", "reason": "other"})["reason"] is None


# ---- классификация NS: ничего не теряется молча ----


def test_unreadable_ns_name_makes_zone_unknown_not_provider():
    table = {("example.ru", "NS"): [d.Record("NS", "ns1.beget.com"), d.Record("NS", "ns_x.evil.ru"),
                                   d.Record("NS", "ns2.beget.com")]}
    view, _ = run(table)
    assert view["provider"] == "unknown" and view["zone"] == "example.ru"
    assert view["ns"] == ["ns1.beget.com", "ns2.beget.com"]  # читаемые показываем, нечитаемое не показываем
    view, _ = run({("example.ru", "NS"): [d.Record("NS", "ns_x.evil.ru")]})
    assert view["provider"] == "unknown" and view["ns"] == []  # все нечитаемые: зона есть, держатель не определен


def test_ns_beyond_display_limit_still_take_part_in_classification():
    cloudflare = ["n%d.ns.cloudflare.com" % i for i in range(8)]
    view, _ = run({("example.ru", "NS"): ns_records(*cloudflare)})
    assert view["provider"] == "cloudflare" and len(view["ns"]) == 8
    view, _ = run({("example.ru", "NS"): ns_records(*cloudflare, "ns1.other.example")})
    assert view["provider"] == "unknown"  # девятый чужой виден классификации, хотя показ режется по MAX_NS
    assert len(view["ns"]) == di.MAX_NS
    many = ["n%d.ns.cloudflare.com" % i for i in range(20)]
    view, _ = run({("example.ru", "NS"): ns_records(*many)})
    assert view["provider"] == "cloudflare" and len(view["ns"]) == di.MAX_NS


def test_wire_nonascii_ns_name_is_not_dropped():
    bad = (2, b"\x03ns1\x06b\xc3\xa9get\x03com\x00")
    resolver, _ = wire({(None, "example.ru", "NS"): [rr_ns("ns1.beget.com"), bad]})
    assert di.discover("example.ru", di.Lookup(resolver))["provider"] == "unknown"


def test_more_ns_than_the_limit_is_unknown_never_the_first_64_provider():
    """64 имени Cloudflare от одного резолвера и чужой от другого: объединение 65 не режется до классификации в «cloudflare»."""
    cloudflare = [d.Record("NS", "n%d.ns.cloudflare.com" % i) for i in range(di.MAX_ALL_NS)]
    foreign = [d.Record("NS", "ns1.other.example")]

    class TwoResolvers(FakeDns):
        def lookup(self, name, rtype):
            if (name, rtype) != ("example.ru", "NS"):
                return super().lookup(name, rtype)
            return {"1.1.1.1": d.Answer(0, tuple(cloudflare)), "8.8.8.8": d.Answer(0, tuple(foreign))}

    view = di.discover("example.ru", di.Lookup(TwoResolvers()))
    assert view["provider"] == "unknown" and view["reason"] == "too_many_ns" and view["zone"] == "example.ru"
    assert len(view["ns"]) == di.MAX_NS and "<invalid>" not in view["ns"]
    # ровно предел: провайдер определяется, причины нет
    view, _ = run({("example.ru", "NS"): cloudflare})
    assert view["provider"] == "cloudflare" and view["reason"] is None
    # 65 Cloudflare в объединении: тоже unknown
    class Split(FakeDns):
        def lookup(self, name, rtype):
            if (name, rtype) != ("example.ru", "NS"):
                return super().lookup(name, rtype)
            more = [d.Record("NS", "x%d.ns.cloudflare.com" % i) for i in range(5)]
            return {"1.1.1.1": d.Answer(0, tuple(cloudflare)), "8.8.8.8": d.Answer(0, tuple(more))}
    assert di.discover("example.ru", di.Lookup(Split()))["provider"] == "unknown"


def test_clean_view_keeps_too_many_ns_reason():
    assert di.clean_view({"provider": "unknown", "reason": "too_many_ns"})["reason"] == "too_many_ns"


def test_long_domain_connect_value_is_not_matched_against_pattern():
    table = {("example.ru", "NS"): BEGET, ("_domainconnect.example.ru", "TXT"): txt("a." * 5000 + "com")}
    view, _ = run(table)
    assert view["domain_connect"] == {"status": "not_found", "value": None}
