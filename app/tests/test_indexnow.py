"""Только синтетические данные, подставные отправитель и журнал, без сети."""
import pytest

from echo_api.indexnow import MAX_BATCH, Change, Reservation, SiteKey, plan, submit

SITE = SiteKey("example.com", "a" * 32)
CHANGE = Change("https://example.com/article", "1" * 64)


class FakeLedger:
    def __init__(self):
        self.versions = {}
        self.results = []

    def reserve(self, site, changes):
        selected = tuple(c for c in changes if self.versions.get((site.host, c.url)) != c.sha256)
        for c in selected:
            self.versions[site.host, c.url] = c.sha256
        return Reservation("test", selected) if selected else None

    def finish(self, reservation, outcome, status):
        self.results.append((outcome, status))


def test_key_file():
    site = SiteKey.generate("example.com")
    name, value = site.key_file()
    assert name == value.decode() + ".txt"
    assert len(value) == 32 and site.key not in repr(site)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "a..example.com", "https://example.com", "example.com:443"])
def test_invalid_host(host):
    with pytest.raises(ValueError):
        SiteKey.generate(host)


@pytest.mark.parametrize("url", ["https://evil.example/article", "https://example.com.evil.example/article",
                                 "https://user@example.com/article", "http://example.com/article",
                                 "https://example.com/article?token=x", "https://example.com/article#x",
                                 "https://example.com:443/article", " https://example.com/article",
                                 "https://example.com/%xx", "https://example.com/a\\b"])
def test_invalid_url_rejects_entire_batch(url):
    ledger = FakeLedger()
    with pytest.raises(ValueError):
        submit(SITE, [CHANGE, Change(url, "2" * 64)], ledger, verified=True, send=lambda _: 200)
    assert not ledger.versions and not ledger.results


def test_batch_dedupe_and_size():
    items = [Change(f"https://example.com/{i}", "1" * 64) for i in range(MAX_BATCH + 1)]
    assert [len(x) for x in plan(SITE, items + items[:1])] == [MAX_BATCH, 1]
    with pytest.raises(ValueError, match="conflicting_versions"):
        plan(SITE, [CHANGE, Change(CHANGE.url, "2" * 64)])


def test_disabled_no_send():
    ledger = FakeLedger()
    assert submit(SITE, [CHANGE], ledger, verified=False, send=lambda _: pytest.fail("send")) == []
    assert not ledger.versions


def test_send_only_changed():
    ledger = FakeLedger()
    calls = []

    def send(payload):
        calls.append(payload)
        assert ledger.versions[(SITE.host, CHANGE.url)]  # резерв до сети
        return 200

    assert submit(SITE, [CHANGE, CHANGE], ledger, verified=True, send=send)[0].status == 200
    assert calls[0] == {"host": SITE.host, "key": SITE.key, "urlList": [CHANGE.url]}
    assert submit(SITE, [CHANGE], ledger, verified=True, send=send) == []
    assert submit(SITE, [Change(CHANGE.url, "2" * 64)], ledger, verified=True, send=send)
    assert len(calls) == 2


@pytest.mark.parametrize(("status", "outcome"), [(200, "received"), (202, "key_pending"), (400, "invalid"),
                                               (403, "invalid_key"), (422, "invalid"), (429, "rate_limited"),
                                               (503, "unknown"), (302, "unknown")])
def test_status_journal(status, outcome):
    ledger = FakeLedger()
    receipt = submit(SITE, [CHANGE], ledger, verified=True, send=lambda _: status)[0]
    assert (receipt.outcome, receipt.status) == (outcome, status)
    assert ledger.results == [(outcome, status)]


def test_network_unknown_no_repeat():
    ledger = FakeLedger()

    def fail(_):
        raise RuntimeError(SITE.key)

    receipt = submit(SITE, [CHANGE], ledger, verified=True, send=fail)[0]
    assert receipt.outcome == "unknown" and receipt.status is None
    assert SITE.key not in repr(receipt)
    assert submit(SITE, [CHANGE], ledger, verified=True, send=lambda _: pytest.fail("repeat")) == []


def test_stop_on_rate_limit():
    ledger = FakeLedger()
    items = [Change(f"https://example.com/{i}", "1" * 64) for i in range(MAX_BATCH + 1)]
    receipts = submit(SITE, items, ledger, verified=True, send=lambda _: 429)
    assert len(receipts) == 1 and len(ledger.versions) == MAX_BATCH
