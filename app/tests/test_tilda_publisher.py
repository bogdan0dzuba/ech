"""Инварианты публикации без дублей для адаптера Тильды (ARCHITECTURE.md, тесты 1, 2, 4 и их аналоги для Тильды)."""
import csv
import hashlib
import io
from pathlib import Path

import pytest

from echo_api.publishers.base import Article, Match, Status
from echo_api.publishers.tilda import HaltFlag, InterfaceChanged, PostRef, SessionExpired, TildaPublisher, slug_matches
from echo_api.publishers.tilda_csv import build_csv
from echo_api.publishers.tilda_session import AccountLock

_HTML = "<p>Текст; с \"кавычками\"</p>"
ART = Article(key="echo-1-7", slug="kak-vybrat-kuhnyu", title="Как выбрать кухню", html=_HTML,
              published_on="2026-12-10", description="Кратко", content_sha256=hashlib.sha256(_HTML.encode()).hexdigest())


@pytest.fixture(autouse=True)
def _enc_key(monkeypatch):
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)  # только для тестов: боевой ключ токенов; сессия им НЕ шифруется
    monkeypatch.setenv("TILDA_SESSION_KEY", "C" * 43)
    monkeypatch.setenv("TILDA_ACCOUNT_NAME", "main")


class FakeDriver:
    """Подставная Тильда: список записей в памяти. Сбои включаются полями."""

    def __init__(self, posts=None, fail_open=None, fail_before_commit=None, fail_after_commit=None, add=True):
        self.posts = list(posts or [])
        self.fail_open = fail_open
        self.fail_before_commit, self.fail_after_commit = fail_before_commit, fail_after_commit
        self.add, self.imports, self.closed = add, 0, 0

    def open_feed(self):
        if self.fail_open:
            raise self.fail_open

    def list_posts(self):
        return list(self.posts)

    def import_csv(self, path: Path, commit_callback):
        assert path.exists()
        if self.fail_before_commit:
            raise self.fail_before_commit
        commit_callback()
        self.imports += 1
        if self.add:
            self.posts.append(PostRef(f"https://blog.example/tpost/abc123-{ART.slug}"))
        if self.fail_after_commit:
            raise self.fail_after_commit

    def close(self):
        self.closed += 1


def make(tmp_path, driver):
    notes = []
    pub = TildaPublisher(lambda: driver, HaltFlag(tmp_path / "halt"), notes.append, lambda: AccountLock(tmp_path / "acc.lock"))
    return pub, notes


def test_happy_path_publishes_once(tmp_path):
    d = FakeDriver()
    pub, notes = make(tmp_path, d)
    r = pub.publish(ART)
    assert r.status is Status.PUBLISHED and r.external_id == "abc123" and r.url.endswith("abc123-kak-vybrat-kuhnyu")
    assert d.imports == 1 and d.closed == 1 and not notes


def test_timeout_after_commit_is_unknown_not_failed_and_no_retry(tmp_path):
    d = FakeDriver(fail_after_commit=TimeoutError(), add=True)
    pub, notes = make(tmp_path, d)
    r = pub.publish(ART)
    assert r.status is Status.UNKNOWN and r.needs_human and len(notes) == 1
    assert d.imports == 1
    # сверка находит запись: ровно один пост, вызов не повторяем
    assert pub.reconcile(ART).match is Match.FOUND and d.imports == 1


def test_error_before_commit_is_failed_nothing_written(tmp_path):
    d = FakeDriver(fail_before_commit=RuntimeError("x"))
    pub, notes = make(tmp_path, d)
    r = pub.publish(ART)
    assert r.status is Status.FAILED and d.imports == 0 and d.posts == [] and len(notes) == 1


def test_interface_changed_halts_all_next_calls(tmp_path):
    d = FakeDriver(fail_before_commit=InterfaceChanged("start_write"))
    pub, notes = make(tmp_path, d)
    assert pub.publish(ART).reason == "interface_changed"
    d2 = FakeDriver()
    pub2, notes2 = make(tmp_path, d2)
    r = pub2.publish(ART)
    assert r.status is Status.FAILED and r.reason == "halted" and d2.imports == 0 and notes2 == []
    (tmp_path / "halt").unlink()  # человек снял флаг
    assert pub2.publish(ART).status is Status.PUBLISHED


def test_session_expired_is_failed_and_halts(tmp_path):
    pub, notes = make(tmp_path, FakeDriver(fail_open=SessionExpired("login")))
    r = pub.publish(ART)
    assert r.status is Status.FAILED and r.reason == "session_expired" and (tmp_path / "halt").exists()


def test_existing_post_blocks_import_no_duplicate(tmp_path):
    d = FakeDriver(posts=[PostRef(f"https://b/tpost/zzz-{ART.slug}")])
    pub, _ = make(tmp_path, d)
    r = pub.publish(ART)
    assert r.status is Status.UNKNOWN and r.reason == "post_already_exists" and d.imports == 0


def test_similar_slug_only_ambiguous_on_reconcile_but_does_not_block_import(tmp_path):
    other = PostRef(f"https://b/tpost/zzz-{ART.slug}-2024")  # другая статья, не коллизия
    d = FakeDriver(posts=[other])
    pub, _ = make(tmp_path, d)
    assert pub.reconcile(ART).match is Match.AMBIGUOUS  # для человека при сверке unknown
    r = pub.publish(ART)
    assert r.status is Status.PUBLISHED and d.imports == 1  # а перед импортом похожий slug не мешает


def test_close_failure_does_not_lose_result(tmp_path):
    d = FakeDriver()
    d.close = lambda: (_ for _ in ()).throw(RuntimeError("browser died"))
    pub, _ = make(tmp_path, d)
    assert pub.publish(ART).status is Status.PUBLISHED


def test_factory_failure_is_failed_result(tmp_path):
    def boom():
        raise ImportError("playwright")

    notes = []
    pub = TildaPublisher(boom, HaltFlag(tmp_path / "halt"), notes.append, lambda: AccountLock(tmp_path / "acc.lock"))
    assert pub.publish(ART).status is Status.FAILED and len(notes) == 1


def test_import_ok_but_post_not_visible_is_unknown(tmp_path):
    d = FakeDriver(add=False)
    pub, notes = make(tmp_path, d)
    r = pub.publish(ART)
    assert r.status is Status.UNKNOWN and r.reason == "not_found_after_import" and len(notes) == 1


@pytest.mark.parametrize("url,expect", [
    ("https://b/tpost/abc-kak-vybrat-kuhnyu", "exact"),
    ("https://b/tpost/abc-kak-vybrat-kuhnyu-2", "similar"),
    ("https://b/tpost/abc-kak-vybrat-kuhnyu-dlya-malenkoy", "no"),  # другая статья с общим началом
    ("https://b/page/kak-vybrat-kuhnyu", "no"),
])
def test_slug_matching(url, expect):
    assert slug_matches(url, ART.slug) == expect


def test_csv_roundtrip_and_validation():
    raw = build_csv([ART])
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows == [{"Title": ART.title, "Descr": "Кратко", "Text": ART.html, "Date": "2026-12-10", "Slug": ART.slug}]
    with pytest.raises(ValueError):
        build_csv([Article("k", "Плохой Slug", "t", "<p>x</p>", "2026-12-10")])
    with pytest.raises(ValueError):
        build_csv([Article("k", "ok", " ", "<p>x</p>", "2026-12-10")])
    with pytest.raises(ValueError):
        build_csv([Article("k", "ok\n", "t", "<p>x</p>", "2026-12-10")])


def test_reconcile_while_halted_raises_halted(tmp_path):
    from echo_api.publishers.tilda import Halted

    (tmp_path / "halt").write_text("x")
    pub, _ = make(tmp_path, FakeDriver())
    with pytest.raises(Halted):
        pub.reconcile(ART)


def test_not_found_after_import_halts(tmp_path):
    pub, _ = make(tmp_path, FakeDriver(add=False))
    assert pub.publish(ART).reason == "not_found_after_import" and (tmp_path / "halt").exists()


def test_title_match_without_slug_is_ambiguous_on_reconcile(tmp_path):
    d = FakeDriver(posts=[PostRef("https://b/tpost/zzz-drugoy-slug", title=ART.title)])
    pub, _ = make(tmp_path, d)
    assert pub.reconcile(ART).match is Match.AMBIGUOUS
    assert pub.publish(ART).status is Status.PUBLISHED  # до импорта заголовок не блокирует, после он нашелся бы по slug


def test_cli_requires_explicit_account_config_and_test_project(monkeypatch, tmp_path):
    from echo_api.publishers import cli

    base = {"TILDA_FEED_URL": "https://tilda.cc/feed?projectid=1", "TILDA_PROJECT_ID": "1",
            "TILDA_STORAGE_STATE": str(tmp_path / "s.enc"), "TILDA_ACCOUNT_LOCK": str(tmp_path / "a.lock"),
            "TILDA_HALT_FLAG": "halt.flag"}
    for k, v in base.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit):  # флаг остановки не абсолютный
        cli._publisher()
    monkeypatch.setenv("TILDA_HALT_FLAG", str(tmp_path / "flag" / "halt.flag"))
    monkeypatch.delenv("TILDA_TEST_PROJECT_ID", raising=False)
    with pytest.raises(SystemExit):
        cli._publisher(publishing=True)
    cli._publisher()  # сверка и build не требуют тестового проекта
    monkeypatch.delenv("TILDA_ACCOUNT_LOCK")
    with pytest.raises(SystemExit):  # блокировка обязательна: запасного пути рядом с сессией в рабочей сборке нет
        cli._publisher()
