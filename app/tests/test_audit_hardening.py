"""Усиление открытого аудита (решение 59): замечания проверки 1 к PR 172: M1 (только этот сайт), M2 (лимит по
домену), M3 (IPv6 /48), L1-L3 (учет лимитов, опрос без записи). Проверки на точный SHA делают независимые проверяющие."""
import unittest

import pytest
import test_audit_api as base
from sqlalchemy import func, select, text
from test_site_probe import ProbeCase, html

from echo_api import audit_service
from echo_api import site_probe as sp
from echo_api.main import app
from echo_api.models import AuditHit, AuditReport

Deferred, other, start = base.Deferred, base.other, base.start
prober, pub = base.prober, base.pub  # фикстуры из test_audit_api


# ---------------------------------------------------------------- M1: открытая проба ходит только на введенный сайт

class SameSiteProbe(ProbeCase):
    def run_public(self, url='http://site.test/'):
        return self.run_probe(url, same_site_only=True)

    def test_redirect_to_foreign_host_is_not_requested(self):
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://victim.test/'}, '')
        result = self.run_public()
        self.assertEqual(result['reason_code'], 'foreign_host')
        self.assertEqual([r[0] for r in self.site.requests], ['site.test'])
        self.assertNotIn('victim.test', self.resolved)  # даже имя чужого сайта не разрешалось

    def test_www_and_bare_are_one_site(self):
        self.site.routes[('site.test', '/')] = (301, {'Location': 'http://www.site.test/'}, '')
        self.home(html('<html>ok</html>'), host='www.site.test')
        result = self.run_public()
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['final_url'], 'http://www.site.test/')

    def test_other_subdomain_is_foreign(self):
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://shop.site.test/'}, '')
        self.assertEqual(self.run_public()['reason_code'], 'foreign_host')

    def test_at_most_three_redirects(self):
        self.site.routes[('site.test', '/')] = (302, {'Location': '/'}, '')
        self.assertEqual(self.run_public()['reason_code'], 'too_many_redirects')
        self.assertEqual(len(self.site.requests), sp.PUBLIC_MAX_REDIRECTS + 1)

    def test_sitemaps_on_foreign_hosts_are_skipped(self):
        self.home(html('<html>ok</html>'))
        self.site.routes[('site.test', '/robots.txt')] = (200, {'Content-Type': 'text/plain'}, (
            'Sitemap: http://victim1.test/a.xml\nSitemap: http://victim2.test/b.xml\n'
            'Sitemap: http://site.test/own.xml\n'))
        self.site.routes[('site.test', '/own.xml')] = (200, {}, '<urlset><url><loc>http://site.test/</loc></url></urlset>')
        result = self.run_public()
        hosts = {h for h, _p, _u, _a in self.site.requests}
        self.assertEqual(hosts, {'site.test'})
        self.assertEqual(result['sitemap']['url'], 'http://site.test/own.xml')

    def test_closed_probe_still_follows_other_hosts(self):
        """Закрытая проба кабинета (подключение клиента) прежняя: переход на другой публичный хост разрешен."""
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://second.test/'}, '')
        self.home(html('<html>ok</html>'), host='second.test')
        self.assertEqual(self.run_probe()['status'], 'ok')

    def test_amplification_bound_for_one_request(self):
        """Один запуск: все запросы только на введенный сайт, число запросов ограничено."""
        self.site.routes[('site.test', '/')] = (302, {'Location': 'http://other.test/'}, '')
        self.site.routes[('site.test', '/robots.txt')] = (200, {}, 'Sitemap: http://x1.test/a\nSitemap: http://x2.test/b\n')
        self.run_public()
        self.assertTrue(all(h == 'site.test' for h, *_ in self.site.requests))
        self.assertLessEqual(len(self.site.requests), 3 * (sp.PUBLIC_MAX_REDIRECTS + 1))


def test_audit_runs_public_probe_only_same_site(monkeypatch):
    seen = {}

    def fake(url, **kw):
        seen.update(kw)
        return {"checked_at": "2026-12-10T10:00:00Z", "status": "ok"}

    monkeypatch.setattr(sp, "probe", fake)
    audit_service.run_probe("https://example.ru")
    assert seen == {"same_site_only": True}


# ---------------------------------------------------------------- M2: лимит по регистрируемому домену

@pytest.mark.parametrize("host,expected", [
    ("victim.ru", "victim.ru"), ("s0.victim.ru", "victim.ru"), ("a.b.victim.ru", "victim.ru"),
    ("www.victim.com", "victim.com"), ("shop.victim.com.ru", "victim.com.ru"), ("victim.msk.ru", "victim.msk.ru"),
    ("x.victim.msk.ru", "victim.msk.ru"), ("victim.co.uk", "victim.co.uk"), ("u1.tilda.ws", "u1.tilda.ws"),
    ("a.u1.tilda.ws", "u1.tilda.ws"), ("xn--e1afmkfd.xn--p1ai", "xn--e1afmkfd.xn--p1ai"),
    ("s1.xn--e1afmkfd.xn--p1ai", "xn--e1afmkfd.xn--p1ai"), ("localhost", "localhost"),
])
def test_registrable_domain(host, expected):
    assert audit_service.registrable_domain(host) == expected


def test_subdomains_share_one_domain_limit(pub, db, prober):
    for i in range(3):
        assert start(other("198.51.100.%d" % (i + 1)), "s%d.victim.ru" % i).status_code == 200
        db.execute(text("UPDATE audit_report SET finished_at = now() - interval '1 hour'"))  # свежесть вышла
        db.commit()
    assert len(prober.calls) == 3
    r = start(other("198.51.100.9"), "s9.victim.ru")
    assert r.status_code == 429 and r.json()["scope"] == "domain" and len(prober.calls) == 3
    assert start(other("198.51.100.9"), "victim.ru").status_code == 429
    assert start(other("198.51.100.9"), "innocent.ru").status_code == 200  # другой домен не пострадал


# ---------------------------------------------------------------- M3: сеть IPv6 /48

def test_network_subject_groups_ipv6_48_only():
    a, b = audit_service.network_subject("2001:db8:1:1::1"), audit_service.network_subject("2001:db8:1:ffff::9")
    assert a and a == b
    assert audit_service.network_subject("2001:db8:2:1::1") != a
    assert audit_service.network_subject("203.0.113.5") is None and audit_service.network_subject("::ffff:203.0.113.5") is None
    assert audit_service.network_subject(None) is None and audit_service.network_subject("junk") is None
    assert audit_service.visitor_subject("2001:db8:1:1::1") != audit_service.visitor_subject("2001:db8:1:2::1")  # /64 разные


def test_one_ipv6_48_cannot_open_65536_visitors(pub, monkeypatch):
    monkeypatch.setattr(audit_service, "LIMIT_CREATE_NET", ((3600, 8),))
    codes = [start(other("2001:db8:7:%x::1" % i), "net%d.ru" % i).status_code for i in range(1, 12)]  # 11 разных /64
    assert codes == [200] * 8 + [429] * 3
    assert start(other("2001:db8:8:1::1"), "net-ok.ru").status_code == 200  # другая /48 не пострадала
    assert start(other("203.0.113.77"), "net-v4.ru").status_code == 200


# ---------------------------------------------------------------- L1/L2: учет лимитов целиком или никак

def hits(db, kind=None):
    q = select(func.count()).select_from(AuditHit)
    return db.scalar(q.where(AuditHit.kind == kind) if kind else q)


def test_busy_refusal_does_not_spend_domain_or_visitor_limit(pub, db, prober, monkeypatch):
    monkeypatch.setattr(audit_service, "LIMIT_GLOBAL", ((3600, 1),))
    assert start(other("198.51.100.1"), "first.ru").status_code == 200
    before = (hits(db, "host"), hits(db, "create"), hits(db, "all"))
    for i in range(3):  # общий потолок исчерпан: три отказа «занято» не тратят лимит чужого домена
        r = start(other("198.51.100.2"), "victim.ru")
        assert r.status_code == 503
    assert (hits(db, "host"), hits(db, "create"), hits(db, "all")) == before
    monkeypatch.setattr(audit_service, "LIMIT_GLOBAL", ((3600, 600),))
    assert start(other("198.51.100.3"), "victim.ru").status_code == 200  # домен жертвы свободен


def test_burst_from_one_ip_spends_only_accepted_reports(pub, db, prober):
    codes = [start(pub, "burst%d.ru" % i).status_code for i in range(16)]
    assert codes.count(200) == 6 and codes.count(429) == 10
    assert hits(db, "host") == 6 and hits(db, "all") == 6 and hits(db, "create") == 6  # не 15 списаний


def test_hit_many_is_all_or_nothing(db):
    limits = ((3600, 1),)
    items = [("a", "k1", "s", limits), ("b", "k2", "s", limits)]
    assert audit_service.hit_many(db, items) is None and hits(db) == 2
    refused = audit_service.hit_many(db, [("c", "k3", "s", limits), ("b", "k2", "s", limits)])
    assert refused and refused[0] == "b" and hits(db) == 2  # k3 не записан: отказ по b


# ---------------------------------------------------------------- L3: опрос не пишет в базу

def test_poll_does_not_reap_other_reports_or_write(pub, db, prober):
    queue = Deferred()
    app.dependency_overrides[audit_service.get_runner] = lambda: queue
    stale = start(other("198.51.100.1"), "stale.ru").json()["key"]
    live = start(other("198.51.100.2"), "live.ru").json()["key"]
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '10 minutes' WHERE host = 'stale.ru'"))
    db.commit()
    before = db.scalar(select(func.txid_current()))
    for _ in range(3):  # неизвестный ключ и ключ живой проверки: ни одной записи
        assert pub.get("/public/audit/" + "A" * 43).status_code == 404
        assert pub.get("/public/audit/" + live).json()["status"] in ("queued", "running")
    after = db.scalar(select(func.txid_current()))
    assert after - before <= 7  # только свои txid_current: чужих транзакций с записью нет
    stale_row = db.scalar(select(AuditReport).where(AuditReport.host == "stale.ru"))
    db.refresh(stale_row)
    assert stale_row.status == "queued"  # другой отчет опрос не трогает
    assert pub.get("/public/audit/" + stale).json()["status"] == "failed"  # свой зависший оборван честно


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- потолок очереди при параллельных запросах (замечание проверки «сломай»)

def test_pending_ceiling_holds_under_parallel_requests(db, monkeypatch):
    import threading

    from echo_api.database import session_factory

    monkeypatch.setattr(audit_service, "MAX_PENDING", 2)
    monkeypatch.setattr(audit_service, "LIMIT_CREATE", ((3600, 100),))
    queue = Deferred()
    results, barrier = [], threading.Barrier(8)

    def worker(i):
        with session_factory()() as s:
            barrier.wait()
            try:
                audit_service.create(s, "par%d.ru" % i, "198.51.100.%d" % (i + 1), lambda u: {}, queue)
                results.append("ok")
            except audit_service.AuditError as exc:
                results.append(exc.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert results.count("ok") == 2 and results.count("busy") == 6, results
    assert db.scalar(select(func.count()).select_from(AuditReport)) == 2
