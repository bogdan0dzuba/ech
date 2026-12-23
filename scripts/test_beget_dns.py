import contextlib
import io
import os
import unittest
from unittest import mock

import beget_dns as b

IP = "159.194.252.11"


class Fake:
    """Подмена call(): хранит записи в памяти и пишет журнал вызовов."""
    def __init__(self, subs=None, dns_only=None, getdata_error=None):
        self.subs = subs or {}  # fqdn -> {"A": [...], "CNAME": [...]}
        self.dns_only = dns_only or {}  # записи в DNS без сущности «поддомен» (их нет в getSubdomainList)
        self.getdata_error = getdata_error
        self.log = []

    def __call__(self, method, data=None):
        self.log.append((method, data))
        if method == "domain/getList":
            return [{"id": 1, "fqdn": "echo-ai.tech"}]
        if method == "domain/getSubdomainList":
            return [{"fqdn": k} for k in self.subs]
        if method == "dns/getData":
            if self.getdata_error:
                raise b.DnsError("dns/getData: лимит", self.getdata_error)
            recs = self.subs.get(data["fqdn"]) or self.dns_only.get(data["fqdn"])
            if recs is None:
                raise b.DnsError("dns/getData: нет такого", "METHOD_FAILED")
            return {"records": {t: [{"value": v} for v in vs] for t, vs in recs.items()}}
        if method == "domain/addSubdomainVirtual":
            self.subs[f"{data['subdomain']}.echo-ai.tech"] = {"A": ["10.0.0.1"]}
            return True
        if method == "dns/changeRecords":
            self.subs[data["fqdn"]] = {"A": [r["value"] for r in data["records"]["A"]]}
            return True
        raise AssertionError(method)

    def changes(self):
        return [d for m, d in self.log if m == "dns/changeRecords"]


def run(fake, *args, auth=()):
    with mock.patch.object(b, "call", fake), mock.patch.object(b, "auth_answers", lambda fqdn: list(auth)):
        return b.main(list(args))


class Wildcard(unittest.TestCase):
    """`*.b` и проверочное имя под b (решение 129, Issue #497): только узкие формы, apply создает родителя и одну запись."""

    def test_validate_forms(self):
        z = {"echo-ai.tech"}
        self.assertEqual(b.validate("echo-ai.tech", ["*.b"], IP, z, "apply"), ["*.b.echo-ai.tech"])
        self.assertEqual(b.validate("echo-ai.tech", ["*.b"], IP, z, "plan"), ["*.b.echo-ai.tech"])
        self.assertEqual(b.validate("echo-ai.tech", ["probe-0001.b", "*.b", "app"], IP, z, "check"),
                         ["probe-0001.b.echo-ai.tech", "*.b.echo-ai.tech", "app.echo-ai.tech"])
        for action in ("plan", "apply"):  # проба только для check: иначе apply создавал бы произвольные имена
            with self.assertRaises(b.DnsError):
                b.validate("echo-ai.tech", ["probe-0001.b"], IP, z, action)
        for bad in ["*", "*.", "**.b", "*.*", "*.b.b", "*.app", "x.app", "*.-b", "a.b.b", "*.b.echo-ai.tech", "b.*", "*x.b", "x*.b"]:
            for action in ("plan", "apply", "check"):
                with self.assertRaises(b.DnsError, msg=f"{bad} {action}"):
                    b.validate("echo-ai.tech", [bad], IP, z, action)
        with self.assertRaises(b.DnsError):
            b.validate("other.ru", ["*.b"], IP, {"echo-ai.tech"}, "apply")

    def test_plan_readonly_reports_parent(self):
        f = Fake()
        with mock.patch("builtins.print") as pr:
            self.assertEqual(run(f, "--action", "plan", "--names", "*.b"), 0)
        self.assertEqual(f.changes(), [])
        self.assertFalse([m for m, _ in f.log if m == "domain/addSubdomainVirtual"])
        self.assertIn("apply создаст узел", " ".join(str(c.args[0]) for c in pr.call_args_list))

    def test_apply_creates_parent_then_one_record(self):
        f = Fake()
        self.assertEqual(run(f, "--action", "apply", "--names", "*.b"), 0)
        adds = [d for m, d in f.log if m == "domain/addSubdomainVirtual"]
        self.assertEqual(adds, [{"subdomain": "b", "domain_id": 1}])
        self.assertEqual(f.changes(), [{"fqdn": "*.b.echo-ai.tech", "records": {"A": [{"priority": 10, "value": IP}]}}])
        self.assertEqual(f.subs["b.echo-ai.tech"], {"A": ["10.0.0.1"]})  # записи родителя не менялись

    def test_apply_keeps_existing_parent(self):
        f = Fake({"b.echo-ai.tech": {"A": [IP]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "*.b"), 0)
        self.assertEqual([m for m, _ in f.log if m == "domain/addSubdomainVirtual"], [])
        self.assertEqual([d["fqdn"] for d in f.changes()], ["*.b.echo-ai.tech"])

    def test_idempotent_and_conflict(self):
        f = Fake({"b.echo-ai.tech": {"A": [IP]}, "*.b.echo-ai.tech": {"A": [IP]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "*.b"), 0)
        self.assertEqual(f.changes(), [])
        f = Fake({"b.echo-ai.tech": {"A": [IP]}, "*.b.echo-ai.tech": {"A": ["1.2.3.4"]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "*.b"), 1)
        self.assertEqual(f.changes(), [])
        f = Fake({"b.echo-ai.tech": {"A": [IP]}, "*.b.echo-ai.tech": {"CNAME": ["x.example.com"]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "*.b"), 1)
        self.assertEqual(f.changes(), [])

    def test_unconfirmed_read_is_reported_not_swallowed(self):
        class NoRead(Fake):
            def __call__(self, method, data=None):
                if method == "dns/getData" and data["fqdn"].startswith("*."):
                    self.log.append((method, data))
                    raise b.DnsError("dns/getData: нет такого", "METHOD_FAILED")
                return super().__call__(method, data)
        f = NoRead({"b.echo-ai.tech": {"A": [IP]}})
        with mock.patch("builtins.print") as pr:
            self.assertEqual(run(f, "--action", "apply", "--names", "*.b"), 1)
        self.assertEqual(len(f.changes()), 1)
        self.assertIn("запустите check", " ".join(str(c.args[0]) for c in pr.call_args_list))

    def test_check_probe_without_secrets_and_api(self):
        seen = []
        with mock.patch.object(b, "dig", lambda server, fqdn: seen.append((server, fqdn)) or [IP]), \
                mock.patch.object(b.shutil, "which", lambda x: "/usr/bin/dig"), \
                mock.patch.object(b, "call", side_effect=AssertionError("API не нужен")):
            self.assertEqual(b.main(["--action", "check", "--names", "probe-0001.b,*.b"]), 0)
        self.assertEqual({f for _, f in seen}, {"probe-0001.b.echo-ai.tech", "*.b.echo-ai.tech"})

    def _out(self, f, *args, auth=()):
        with mock.patch("builtins.print") as pr:
            rc = run(f, *args, auth=auth)
        return rc, " ".join(str(c.args[0]) for c in pr.call_args_list)

    def test_parent_with_foreign_records_stops_before_write(self):
        f = Fake({"b.echo-ai.tech": {"A": [IP], "MX": ["mail.example.com"]}})
        rc, out = self._out(f, "--action", "apply", "--names", "*.b")
        self.assertEqual(rc, 1)
        self.assertEqual(f.changes(), [])
        self.assertIn("могла бы их заменить", out)
        rc, out = self._out(Fake({"b.echo-ai.tech": {"A": [IP], "MX": ["m"]}}), "--action", "plan", "--names", "*.b")
        self.assertIn("MX", out)
        self.assertIn("apply остановится", out)

    def test_beget_default_records_do_not_stop_wildcard(self):
        defaults = {"A": ["87.236.19.118"], "MX": ["mx1.beget.com.", "mx2.beget.com"], "TXT": ["v=spf1 redirect=beget.com"]}
        f = Fake({"b.echo-ai.tech": dict(defaults)})
        rc, out = self._out(f, "--action", "apply", "--names", "*.b")
        self.assertEqual(rc, 0, out)
        self.assertEqual([d["fqdn"] for d in f.changes()], ["*.b.echo-ai.tech"])
        self.assertIn("mx1.beget.com", out)  # прежние значения в журнале до записи
        self.assertEqual(f.subs["b.echo-ai.tech"], defaults)

    def test_parent_with_anything_but_beget_defaults_stops(self):
        for extra in ({"MX": ["mx1.beget.com", "mail.example.com"]}, {"MX": ["beget.com.example.org"]},
                      {"MX": ["mx.notbeget.com"]}, {"TXT": ["google-site-verification=abc"]},
                      {"TXT": ["v=spf1"]}, {"TXT": ["v=spf1 -all"]}, {"TXT": ["v=spf1 ~all"]}, {"TXT": [""]}, {"MX": [""]},
                      {"TXT": ["v=spf1 redirect=beget.com", "token=1"]}, {"TXT": ["v=spf1 include:example.com ~all"]},
                      {"CNAME": ["x.beget.com"]}, {"NS": ["ns1.beget.com"]}, {"CAA": ['0 issue "letsencrypt.org"']}):
            f = Fake({"b.echo-ai.tech": {"A": [IP], **extra}})
            rc, out = self._out(f, "--action", "apply", "--names", "*.b")
            self.assertEqual(rc, 1, extra)
            self.assertEqual(f.changes(), [], extra)

    def test_beget_ru_defaults_and_plan_shows_values(self):
        f = Fake({"b.echo-ai.tech": {"A": [IP], "MX": ["mx1.beget.ru"], "TXT": ["v=spf1 include:beget.ru ~all"]}})
        rc, out = self._out(f, "--action", "plan", "--names", "*.b")
        self.assertEqual(rc, 0)
        self.assertIn("mx1.beget.ru", out)
        self.assertNotIn("apply остановится", out)

    def test_changed_mx_or_txt_value_after_write_is_reported(self):
        before = {"A": [IP], "MX": ["mx1.beget.com"], "TXT": ["v=spf1 redirect=beget.com"]}
        for typ, value in (("MX", "mx2.beget.com"), ("TXT", "v=spf1 redirect=beget.ru")):
            class Swap(Fake):  # запись `*.b` прошла, но значение у родителя подменилось
                def __call__(self, method, data=None):
                    out = super().__call__(method, data)
                    if method == "dns/changeRecords":
                        self.subs["b.echo-ai.tech"] = {**before, typ: [value]}
                    return out
            rc, out = self._out(Swap({"b.echo-ai.tech": dict(before)}), "--action", "apply", "--names", "*.b")
            self.assertEqual(rc, 1, typ)
            self.assertIn("родитель изменился", out)
            self.assertIn(before[typ][0], out)  # прежнее значение названо для ручного восстановления

    def test_value_reads_beget_field_names(self):
        st = b.norm_records({"records": {"MX": [{"exchange": "mx1.beget.com", "preference": 10}],
                                         "TXT": [{"txtdata": "v=spf1 redirect=beget.com", "ttl": 300}]}})
        self.assertFalse(b.parent_conflict(st))

    def test_parent_outside_subdomain_list_stops(self):
        f = Fake(dns_only={"b.echo-ai.tech": {"A": [IP]}})
        rc, out = self._out(f, "--action", "apply", "--names", "*.b")
        self.assertEqual(rc, 1)
        self.assertEqual(f.changes(), [])

    def test_plan_shows_parent_records(self):
        rc, out = self._out(Fake({"b.echo-ai.tech": {"A": ["5.6.7.8"]}}), "--action", "plan", "--names", "*.b")
        self.assertEqual(rc, 0)
        self.assertIn("есть, A=['5.6.7.8']", out)
        self.assertNotIn("apply создаст узел", out)

    def test_wildcard_overwriting_parent_is_reported_with_old_values(self):
        class Treat(Fake):  # Beget трактует `*.b` как `b`: заменяет набор записей родителя
            def __call__(self, method, data=None):
                if method == "dns/changeRecords" and data["fqdn"].startswith("*."):
                    self.log.append((method, data))
                    self.subs["b.echo-ai.tech"] = {"A": [r["value"] for r in data["records"]["A"]]}
                    return True
                return super().__call__(method, data)
        f = Treat({"b.echo-ai.tech": {"A": ["5.6.7.8"]}})
        rc, out = self._out(f, "--action", "apply", "--names", "*.b")
        self.assertEqual(rc, 1)
        self.assertIn("родитель изменился", out)
        self.assertIn("5.6.7.8", out)  # прежнее значение названо для ручного восстановления

    def test_parent_created_is_logged(self):
        rc, out = self._out(Fake(), "--action", "apply", "--names", "*.b")
        self.assertEqual(rc, 0)
        self.assertIn("узел создан", out)

    def test_wildcard_and_its_parent_in_one_run_rejected(self):
        for names in ("*.b,b", "b,*.b"):
            f = Fake()
            self.assertEqual(run(f, "--action", "plan", "--names", names), 1)
            self.assertEqual(f.log, [])

    def test_newline_in_label_rejected(self):
        z = {"echo-ai.tech"}
        for bad in ["app\n", "probe\n.b", "*.b\n", "*\n.b"]:
            with self.assertRaises(b.DnsError, msg=repr(bad)):
                b.validate("echo-ai.tech", [bad], IP, z, "check")

    def test_regular_name_mismatch_after_write_is_error(self):
        class Lost(Fake):  # запись принята, но не применилась
            def __call__(self, method, data=None):
                if method == "dns/changeRecords":
                    self.log.append((method, data))
                    return True
                return super().__call__(method, data)
        f = Lost()
        rc, out = self._out(f, "--action", "apply", "--names", "app")
        self.assertEqual(rc, 1)
        self.assertIn("не совпала", out)

    def test_regular_name_read_failure_keeps_real_cause(self):
        class Limited(Fake):
            def __call__(self, method, data=None):
                if method == "dns/getData" and any(m == "dns/changeRecords" for m, _ in self.log):
                    raise b.DnsError("dns/getData: лимит запросов", "LIMIT")
                return super().__call__(method, data)
        f = Limited()
        rc, out = self._out(f, "--action", "apply", "--names", "app")
        self.assertEqual(rc, 1)
        self.assertIn("лимит запросов", out)
        self.assertNotIn("не совпала", out)

    def test_parents_env_narrows(self):
        with mock.patch.object(b, "WILDCARD_PARENTS", set()):
            with self.assertRaises(b.DnsError):
                b.validate("echo-ai.tech", ["*.b"], IP, {"echo-ai.tech"}, "apply")


class Cname(unittest.TestCase):
    """Одна запись CNAME блога в тестовой зоне (Issue #497)."""
    Z, F, T = "chuikoff-partners.ru", "blog.chuikoff-partners.ru", "abc123.b.echo-ai.tech"

    def go(self, action="apply", subs=None, auth=(), default=None, zone=None, names="blog", target=None, keep=None,
           ns=("ns1.beget.com", "ns2.beget.com")):
        subs, log = dict(subs or {}), []

        def call(method, data=None):
            log.append((method, data))
            if method == "domain/getList":
                return [{"id": 1, "fqdn": "echo-ai.tech"}, {"id": 7, "fqdn": self.Z}]
            if method == "domain/getSubdomainList":
                return [{"fqdn": k} for k in subs]
            if method == "dns/getData":
                if data["fqdn"] not in subs:
                    raise b.DnsError("нет такого", "METHOD_FAILED")
                return {"records": {t: [{"cname" if t == "CNAME" else "value": v} for v in vs]
                                    for t, vs in subs[data["fqdn"]].items()}}
            if method == "domain/addSubdomainVirtual":
                self.assertEqual(data, {"subdomain": "blog", "domain_id": 7})
                subs[self.F] = default or {"A": ["10.0.0.1"], "MX": ["mx1.beget.com"], "TXT": ["v=spf1 redirect=beget.com"]}
                return True
            if method == "dns/changeRecords":
                if not keep:
                    subs[data["fqdn"]] = {"CNAME": [r["value"] + "." for r in data["records"]["CNAME"]]}
                return True
            raise AssertionError(method)

        with mock.patch.object(b, "call", call), mock.patch.object(b, "auth_answers", lambda fqdn: list(auth)), \
                mock.patch.object(b.shutil, "which", return_value="dig"), \
                mock.patch.object(b, "show_zone", lambda zone: None), \
                mock.patch.object(b, "zone_ns", lambda server, zone: ns if ns is None else list(ns)):
            rc = b.main(["--action", action, "--names", names, "--zone", zone or self.Z, "--cname", target or self.T])
        return rc, [(m, d) for m, d in log if m in ("dns/changeRecords", "domain/addSubdomainVirtual")]

    def test_create_sends_one_cname(self):
        rc, changes = self.go()
        self.assertEqual(rc, 0)
        self.assertEqual(changes[1:], [("dns/changeRecords", {"fqdn": self.F, "records": {"CNAME": [{"priority": 10, "value": self.T}]}})])

    def test_plan_shows_zone_without_txt_values(self):
        answers = {"NS": ["pns61.cloudns.net"], "MX": ["10 mx.example"], "A": [], "TXT": ["\"secret-code\"", "\"spf\""]}
        out = io.StringIO()
        with mock.patch.object(b, "dig_cname", lambda server, fqdn, rtype: answers[rtype]), \
                mock.patch.object(b, "call", lambda method, data: {"is_under_control": True, "is_beget_dns": False, "set_type": 1}), \
                contextlib.redirect_stdout(out):
            b.show_zone(self.Z)
        text = out.getvalue()
        for part in ("NS: pns61.cloudns.net", "MX: 10 mx.example", "A: нет записей", "TXT: 2", "is_under_control=True", "is_beget_dns=False"):
            self.assertIn(part, text)
        self.assertNotIn("secret-code", text)

    def test_zone_served_elsewhere_changes_nothing(self):
        for ns in (("pns61.cloudns.net",), ("ns1.beget.com", "pns61.cloudns.net"),
                   ("ns1.beget.com", "ns3.beget.ru"), (), None):
            for action in ("plan", "apply"):
                with self.subTest(ns=ns, action=action):
                    self.assertEqual(self.go(action, ns=ns), (1, []))

    def test_zone_delegated_by_beget_button_is_accepted(self):
        ns = tuple(f"ns{i}.beget.{z}" for z in ("com", "pro", "ru") for i in (1, 2))
        self.assertEqual(self.go("plan", ns=ns), (0, []))

    def test_plan_and_ready_record_change_nothing(self):
        self.assertEqual(self.go("plan"), (0, []))
        self.assertEqual(self.go(subs={self.F: {"CNAME": [self.T + "."]}}), (0, []))

    def test_any_other_record_stops(self):
        for recs in ({"A": ["1.2.3.4"]}, {"CNAME": ["other.example"]}, {"MX": ["mx1.beget.com"]}, {},
                     {"CNAME": [self.T], "A": ["1.2.3.4"]}, {"CNAME": [self.T], "TXT": ["x"]}, {"CNAME": [self.T, "other.example"]}):
            self.assertEqual(self.go(subs={self.F: recs}), (1, []), recs)
        self.assertEqual(self.go(auth=["1.2.3.4"]), (1, []))  # имя живет в DNS вне списка поддоменов

    def test_stop_after_the_node_is_created_repeats_as_conflict(self):
        node = {"A": ["10.0.0.1"], "MX": ["mx1.beget.com"], "TXT": ["v=spf1 redirect=beget.com"]}
        self.assertEqual(self.go(subs={self.F: node}), (1, []))

    def test_zone_absent_in_the_account(self):
        with mock.patch.object(b, "call", lambda m, d=None: [{"id": 1, "fqdn": "echo-ai.tech"}] if m == "domain/getList" else self.fail(m)):
            self.assertEqual(b.main(["--action", "apply", "--names", "blog", "--zone", self.Z, "--cname", self.T]), 1)

    def test_unexpected_default_or_unconfirmed_write_is_error(self):
        rc, changes = self.go(default={"A": ["10.0.0.1"], "TXT": ["google-site-verification=x"]})
        self.assertEqual((rc, [m for m, _ in changes]), (1, ["domain/addSubdomainVirtual"]))
        self.assertEqual(self.go(keep=True)[0], 1)

    def test_only_narrow_form(self):
        for bad in ({"zone": "echo-ai.tech"}, {"zone": "lida-ai.ru"}, {"names": "*.b"}, {"names": "blog,www"}, {"names": "www"}, {"names": "mail"}, {"names": "a.b"},
                    {"names": "@"}, {"target": "evil.example"}, {"target": "x.y.b.echo-ai.tech"}, {"target": "*.b.echo-ai.tech"},
                    {"target": self.T + "\n"}):
            self.assertEqual(self.go(**bad), (1, []), bad)

    def test_a_records_in_the_test_zone_are_refused(self):
        with mock.patch.object(b, "call", side_effect=AssertionError):
            self.assertEqual(b.main(["--action", "apply", "--names", "blog", "--zone", self.Z]), 1)

    def test_check(self):
        for answers, rc in (([self.T], 0), ([], 1), (None, 1), (["other.example"], 1)):
            with mock.patch.object(b.shutil, "which", return_value="/dig"), mock.patch.object(b, "dig_cname", return_value=answers):
                self.assertEqual(self.go("check")[0], rc, answers)


class Outside(unittest.TestCase):
    """Имена, которые есть в DNS, но не в getSubdomainList (app и api, добавлены владельцем вручную)."""

    def test_dns_only_correct_is_ok_and_untouched(self):
        f = Fake(dns_only={"app.echo-ai.tech": {"A": [IP]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "app"), 0)
        self.assertEqual(f.changes(), [])
        self.assertFalse(any(m == "domain/addSubdomainVirtual" for m, _ in f.log))

    def test_dns_only_wrong_is_conflict(self):
        f = Fake(dns_only={"app.echo-ai.tech": {"A": ["1.2.3.4"]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "app"), 1)
        self.assertEqual(f.changes(), [])

    def test_authoritative_answer_blocks_create(self):
        f = Fake()
        self.assertEqual(run(f, "--action", "apply", "--names", "app", auth=[IP]), 0)  # уже отвечает нужным адресом
        self.assertFalse(any(m == "domain/addSubdomainVirtual" for m, _ in f.log))
        f = Fake()
        self.assertEqual(run(f, "--action", "apply", "--names", "app", auth=["1.2.3.4"]), 1)
        self.assertFalse(any(m == "domain/addSubdomainVirtual" for m, _ in f.log))

    def test_getdata_failure_is_not_absence(self):
        f = Fake(getdata_error="LIMIT_ERROR")
        self.assertEqual(run(f, "--action", "apply", "--names", "app"), 1)
        self.assertFalse(any(m == "domain/addSubdomainVirtual" for m, _ in f.log))


class Dig(unittest.TestCase):
    """auth_answers: любой сбой проверки останавливает план (приемка PR 255)."""

    def _run(self, outs, which="/usr/bin/dig"):
        it = iter(outs)

        def fake_run(cmd, **kw):
            o = next(it)
            if isinstance(o, Exception):
                raise o
            return mock.Mock(returncode=o[0], stdout=o[1])
        with mock.patch.object(b.shutil, "which", lambda n: which), mock.patch.object(b.subprocess, "run", fake_run):
            return b.auth_answers("app.echo-ai.tech")

    H = ";; ->>HEADER<<- opcode: QUERY, status: {st}, id: 1\n;; flags: qr {fl}; QUERY: 1, ANSWER: 0\n"
    NX = (0, H.format(st="NXDOMAIN", fl="aa rd"))
    OK_A = (0, H.format(st="NOERROR", fl="aa rd") + "app.echo-ai.tech. 600 IN A 159.194.252.11\n")
    OK_CNAME = (0, H.format(st="NOERROR", fl="aa rd") + "app.echo-ai.tech. 600 IN CNAME x.ru.\n")
    NODATA = (0, H.format(st="NOERROR", fl="aa rd"))
    NOT_AA = (0, H.format(st="NXDOMAIN", fl="rd ra"))

    def test_absent_only_on_nxdomain_from_both(self):
        self.assertEqual(self._run([self.NX, self.NX]), [])

    def test_answers(self):
        self.assertEqual(self._run([self.NX, self.OK_A]), [IP])
        self.assertEqual(self._run([self.OK_CNAME, self.NX]), ["?"])

    def test_nodata_is_conflict_and_non_authoritative_stops(self):
        self.assertEqual(self._run([self.NODATA, self.NX]), ["?"])
        with self.assertRaises(b.DnsError):
            self._run([self.NOT_AA])
        with self.assertRaises(b.DnsError):
            self._run([self.NX, self.NOT_AA])
        fake_aa = (0, ";; ->>HEADER<<- opcode: QUERY, status: NXDOMAIN, id: 1\n;; flags: qr rd ra; QUERY: 1\n"
                      "x.echo-ai.tech. 1 IN TXT \"flags: aa;\"\n")
        with self.assertRaises(b.DnsError):  # «flags: aa;» в тексте записи не делает ответ авторитетным
            self._run([fake_aa])

    def test_failures_stop(self):
        for outs in ([(9, ";; connection timed out; no servers could be reached\n")],
                     [(0, "")],
                     [(0, ";; ->>HEADER<<- opcode: QUERY, status: SERVFAIL, id: 1\n")],
                     [b.subprocess.TimeoutExpired("dig", 30)],
                     [self.NX, (9, "")]):
            with self.assertRaises(b.DnsError):
                self._run(outs)
        with self.assertRaises(b.DnsError):
            self._run([], which=None)

    def test_plan_stops_without_dig(self):
        f = Fake()
        with mock.patch.object(b, "call", f), mock.patch.object(b.shutil, "which", lambda n: None):
            self.assertEqual(b.main(["--action", "apply", "--names", "app"]), 1)
        self.assertFalse(any(m == "domain/addSubdomainVirtual" for m, _ in f.log))


class T(unittest.TestCase):
    def test_validate_rejects(self):
        for bad in ["", "@", "a.b", "-x", "A_b", "echo-ai.tech"]:
            with self.assertRaises(b.DnsError):
                b.validate("echo-ai.tech", [bad], IP, {"echo-ai.tech"})
        with self.assertRaises(b.DnsError):
            b.validate("other.ru", ["app"], IP, {"echo-ai.tech"})
        with self.assertRaises(b.DnsError):
            b.validate("echo-ai.tech", ["app"], "999.1.1.1", {"echo-ai.tech"})
        with self.assertRaises(b.DnsError):
            b.validate("echo-ai.tech", ["app"], "::1", {"echo-ai.tech"})

    def test_create_and_set(self):
        f = Fake()
        self.assertEqual(run(f, "--action", "apply", "--names", "app,api"), 0)
        self.assertEqual(f.subs["app.echo-ai.tech"]["A"], [IP])
        self.assertEqual(f.subs["api.echo-ai.tech"]["A"], [IP])
        self.assertEqual({d["fqdn"] for d in f.changes()}, {"app.echo-ai.tech", "api.echo-ai.tech"})

    def test_idempotent(self):
        f = Fake({"app.echo-ai.tech": {"A": [IP]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "app"), 0)
        self.assertEqual(f.changes(), [])

    def test_conflict_changes_nothing(self):
        f = Fake({"app.echo-ai.tech": {"A": ["1.2.3.4"]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "app,api"), 1)
        self.assertEqual(f.changes(), [])
        self.assertNotIn("api.echo-ai.tech", f.subs)

    def test_cname_conflict(self):
        f = Fake({"app.echo-ai.tech": {"CNAME": ["x.example.com"]}})
        self.assertEqual(run(f, "--action", "apply", "--names", "app"), 1)
        self.assertEqual(f.changes(), [])

    def test_plan_is_readonly(self):
        f = Fake()
        self.assertEqual(run(f, "--action", "plan", "--names", "app"), 0)
        self.assertEqual(f.changes(), [])
        self.assertFalse([m for m, _ in f.log if m == "domain/addSubdomainVirtual"])

    def test_only_a_records_sent_and_only_subdomain(self):
        f = Fake()
        run(f, "--action", "apply", "--names", "app")
        for d in f.changes():
            self.assertEqual(list(d["records"]), ["A"])
            self.assertNotEqual(d["fqdn"], "echo-ai.tech")

    def test_duplicates_and_getdata_error(self):
        f = Fake()
        self.assertEqual(run(f, "--action", "apply", "--names", "app,app,api"), 0)
        self.assertEqual(len([m for m, _ in f.log if m == "domain/addSubdomainVirtual"]), 2)
        g = Fake({"app.echo-ai.tech": {"A": [IP]}})
        orig = g.__call__
        def boom(method, data=None):
            if method == "dns/getData":
                raise b.DnsError("dns/getData: таймаут")
            return orig(method, data)
        self.assertEqual(run(boom, "--action", "apply", "--names", "app"), 1)
        self.assertFalse([m for m, _ in g.log if m == "domain/addSubdomainVirtual"])

    def test_http_error_shows_code_without_secrets(self):
        import io
        import urllib.error
        err = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b"denied for user1 pw s3cr3tpw"))
        with mock.patch.dict(os.environ, {"BEGET_LOGIN": "user1", "BEGET_API_PASSWORD": "s3cr3tpw"}):
            with mock.patch.object(b.OPENER, "open", side_effect=err):
                with self.assertRaises(b.DnsError) as cm:
                    b.call("domain/getList")
        msg = str(cm.exception)
        self.assertIn("HTTP 403", msg)
        self.assertNotIn("s3cr3tpw", msg)
        self.assertNotIn("user1", msg)

    def test_cookie_retry(self):
        class R:
            def __init__(self, b): self.b = b
            def read(self): return self.b
            def __enter__(self): return self
            def __exit__(self, *a): return False
        calls = []
        def fake_open(req, timeout=0):
            calls.append(req.get_header("Cookie"))
            if len(calls) == 1:
                return R(b"<script>document.cookie = 'bgt=abc123; path=/'; location.reload();</script>")
            return R(b'{"status":"success","answer":{"status":"success","result":[1]}}')
        with mock.patch.dict(os.environ, {"BEGET_LOGIN": "u", "BEGET_API_PASSWORD": "p"}):
            with mock.patch.object(b.OPENER, "open", side_effect=fake_open):
                self.assertEqual(b.call("domain/getList"), [1])
        self.assertEqual(calls, [None, "bgt=abc123"])

    def test_scrub(self):
        with mock.patch.dict(os.environ, {"BEGET_LOGIN": "user1", "BEGET_API_PASSWORD": "s3cr3tpw"}):
            out = b.scrub("ошибка s3cr3tpw для user1")
            self.assertNotIn("s3cr3tpw", out)
            self.assertNotIn("user1", out)

    def test_missing_secrets(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(b.DnsError):
                b.secrets()


if __name__ == "__main__":
    unittest.main()
