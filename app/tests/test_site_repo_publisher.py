"""Канал «репозиторий сайта» с публикатором и доступом (решение 131, docs/SITE-REPO.md, разделы 4-8 и 13, Issue #589).

Настоящий PostgreSQL, поддельный GitHub (httpx.MockTransport) и поддельная страница сайта. Имен репозиториев клиентов
здесь нет (решение 83).
"""
from datetime import timedelta

import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from helpers import ORIGIN
from sqlalchemy import select, text
from test_admin_ai_keys import admin  # noqa: F401 - фикстура
from test_publisher import MERGE, SECRET, T0, Alerts, FakeClock, approve, make_client, new_article, pub, publisher, sha

from echo_api import repo_access, wp_credentials
from echo_api.models import Publication, RepoAccess, Site
from echo_api.publishing import content as c
from echo_api.publishing import live_page, mdrender, post_calls
from echo_api.publishing.github_repo import blob_sha
from echo_api.publishing.live import LiveSource, site_target

SITE = "https://acme.example"
FORMAT = {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md", "url": SITE + "/blog/{slug}/",
          "fields": {"title": "title", "description": "description", "date": "pubDate"}}
PATH = "src/content/blog/kak-vybrat.md"
TARGET = "repo:github:acme-web/site/src/content/blog"


class Page:
    """Поддельная живая проверка публикатора: (url, title, fragment) -> итог. Страница выходит после выкладки."""

    def __init__(self):
        self.live = {}  # url -> заголовок на странице
        self.calls = []

    def __call__(self, url, title="", fragment=""):
        self.calls.append((url, title, fragment))
        if url not in self.live:
            return live_page.NOT_FOUND
        if title and title != self.live[url]:
            return live_page.MISMATCH
        return live_page.OK


class Address:
    def __init__(self, result=live_page.NOT_FOUND):
        self.result = result

    def __call__(self, url):
        return self.result


def setup_client(db, gh=None, *, limit=2, confirm=True, fmt=FORMAT, internal=False):
    """internal: внутренний проект, только ему доступны две статьи в сутки (решение 1792)."""
    cid = make_client(db, slug="acme", site=SITE, site_daily_limit=limit, internal=internal)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.commit()
    gh = gh or FakeGitHub()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_auto_merge(db, cid, None, False)  # здесь сливает владелец; автослияние в test_repo_auto_merge
    if confirm:
        repo_access.set_format(db, cid, fmt, None, html_checked=True)
    return cid, gh


class Env:
    def __init__(self, db, gh, address=None, **kw):
        self.db, self.gh, self.clock, self.page, self.alerts = db, gh, FakeClock(), Page(), Alerts()
        self.source = LiveSource(SECRET, github_transport=gh.transport(), live_check=address or Address())
        self.kw = kw

    def run(self, **advance):
        if advance:
            self.clock.advance(**advance)
        return publisher(self.source, self.clock, self.alerts, live_check=self.page, **self.kw).run_once()

    def go_live(self, slug="kak-vybrat", title="Как выбрать кухню: таблица размеров"):
        self.page.live[SITE + "/blog/%s/" % slug] = title


def row(db, aid):
    return pub(db, aid)


# ---------- основной путь ----------

def test_pr_then_merge_then_live_is_published_with_our_version(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    p = row(db, aid)
    assert p.status == "awaiting" and p.external_id == "1" and p.target == TARGET
    assert p.repo_blob_sha == blob_sha(gh.branches["echo/kak-vybrat"]["files"][PATH])
    assert p.url == SITE + "/blog/kak-vybrat/" and p.published_at is None
    env.run(minutes=31)  # PR открыт: ждем, второго PR нет
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "awaiting_merge" and len(gh.prs) == 1
    gh.merge(1)
    env.run(minutes=31)  # слит, страницы еще нет
    assert row(db, aid).status == "awaiting" and row(db, aid).last_reason == "merged_waiting_live"
    env.go_live()
    env.run(minutes=16)
    p = row(db, aid)
    assert p.status == "published" and p.last_reason == "published" and not p.needs_human
    assert p.published_sha256 == p.attempt_sha256 and p.published_at is not None
    url, title, fragment = env.page.calls[-1]
    assert title == "Как выбрать кухню: таблица размеров"
    assert gh.branches["main"]["files"][PATH]  # статья в ветке сайта только через слияние владельцем


def test_markdown_format_writes_article_markdown_and_follows_it(db):
    """Решение 895, часть 2: свой сборщик (generator custom) получает текст статьи как в файле контента, не HTML."""
    gh = FakeGitHub()
    cid = make_client(db, slug="acme", site=SITE, site_daily_limit=2, internal=True)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.commit()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, {**FORMAT, "generator": "custom", "body": "markdown", "dir": "blog",
                                     "static": {"status": "published"}}, None)
    md = "Первый абзац статьи про кухни и размеры, длиннее сорока знаков.\n\n## Таблица"
    r = c.import_article(db, cid, c.ImportedArticle(
        slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=mdrender.render_markdown(md), body_md=md,
        content_sha256=sha("kak-vybrat-md"), merge_sha=MERGE), now=T0)
    db.commit()
    approve(db, cid, r.article_id)
    post_calls.put(db, cid, None, "site", "Закажите замер на kuhni.ru", user_id=None, now=T0)  # подпись клиента (#1954)
    db.commit()
    aid = r.article_id
    empty = new_article(db, cid, slug="bez-teksta")  # импорт до 0073: markdown пуст, статья не уходит пустой
    env = Env(db, gh)
    env.run()
    p = row(db, aid)
    assert p.status == "awaiting" and p.target == "repo:github:acme-web/site/blog"
    data = gh.branches["echo/kak-vybrat"]["files"]["blog/kak-vybrat.md"].decode()
    assert "\n## Таблица\n" in data and "<p>" not in data and 'status: "published"' in data
    assert data.endswith("## Таблица\n\n***\n\nЗакажите замер на [kuhni.ru](https://kuhni.ru)\n")
    assert row(db, empty).status == "failed" and "no_markdown" in row(db, empty).last_reason
    assert "echo/bez-teksta" not in gh.branches
    gh.merge(1)
    env.go_live()
    env.run(minutes=31)
    assert row(db, aid).status == "published"
    assert "сорока знаков" in env.page.calls[-1][2]  # свой файл: сверка по HTML статьи из того же markdown


def test_markdown_changed_in_database_after_approval_never_reaches_repo(db):
    """Приемка «сломай» 919, С1: body_md изменен мимо импорта после согласования. html сверен, markdown нет:
    в репозиторий со своим сборщиком ничего не уходит (markdown_hash_mismatch)."""
    gh = FakeGitHub()
    cid = make_client(db, slug="acme", site=SITE, site_daily_limit=2)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.commit()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, {**FORMAT, "generator": "custom", "body": "markdown", "dir": "blog"}, None)
    md = "Первый абзац статьи про кухни и размеры, длиннее сорока знаков."
    r = c.import_article(db, cid, c.ImportedArticle(
        slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=mdrender.render_markdown(md), body_md=md,
        content_sha256=sha("kak-vybrat-md2"), merge_sha=MERGE), now=T0)
    db.commit()
    approve(db, cid, r.article_id)
    db.execute(text("UPDATE article SET body_md = :m WHERE id = :a"),
               {"m": "НЕСОГЛАСОВАННЫЙ ТЕКСТ [скидка](https://evil.example)", "a": r.article_id})
    db.commit()
    Env(db, gh).run()
    p = row(db, r.article_id)
    assert p.status == "failed" and "markdown_hash_mismatch" in p.last_reason
    assert gh.writes() == [] and not gh.prs


def test_markdown_swapped_to_javascript_link_with_same_html_never_reaches_repo(db):
    """Приемка «сломай» 919, С3: ссылка javascript: в mdrender становится текстом, HTML совпадает с согласованным,
    но Astro сделал бы из нее живую ссылку. Формат astro + markdown отказывает (unsafe_link) до записи."""
    gh = FakeGitHub()
    cid = make_client(db, slug="acme", site=SITE, site_daily_limit=2)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.commit()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, {**FORMAT, "body": "markdown"}, None, html_checked=True)
    md = "Первый абзац статьи про кухни, скидка и размеры, длиннее сорока знаков."
    r = c.import_article(db, cid, c.ImportedArticle(
        slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=mdrender.render_markdown(md), body_md=md,
        content_sha256=sha("kak-vybrat-md3"), merge_sha=MERGE), now=T0)
    db.commit()
    approve(db, cid, r.article_id)
    swapped = md.replace("скидка", "[скидка](javascript:alert(document.cookie))")
    assert mdrender.render_markdown(swapped) == mdrender.render_markdown(md)  # сверка по HTML разницы не видит
    db.execute(text("UPDATE article SET body_md = :m WHERE id = :a"), {"m": swapped, "a": r.article_id})
    db.commit()
    Env(db, gh).run()
    p = row(db, r.article_id)
    assert p.status == "failed" and "unsafe_link" in p.last_reason
    assert gh.writes() == [] and not gh.prs


def test_heavy_markdown_never_reaches_repo_and_is_not_parsed(db, monkeypatch):
    """Issue 1706: тяжелое тело публикатор не разбирает ни для сверки с HTML, ни при сборке файла."""
    from echo_api.publishing import publisher

    gh = FakeGitHub()
    cid = make_client(db, slug="acme", site=SITE, site_daily_limit=2)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.commit()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, {**FORMAT, "generator": "custom", "body": "markdown", "dir": "blog"}, None)
    md = "слово " * 30_000
    r = c.import_article(db, cid, c.ImportedArticle(
        slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=mdrender.render_markdown(md), body_md=md,
        content_sha256=sha("kak-vybrat-heavy"), merge_sha=MERGE), now=T0)
    db.commit()
    approve(db, cid, r.article_id)
    monkeypatch.setattr(publisher, "render_markdown", lambda *a, **k: pytest.fail("начался разбор"))
    monkeypatch.setattr(mdrender, "render_markdown", lambda *a, **k: pytest.fail("начался разбор"))
    Env(db, gh).run()
    p = row(db, r.article_id)
    assert p.status == "failed" and "markdown_hash_mismatch" in p.last_reason
    assert gh.writes() == [] and not gh.prs


def test_markdown_swapped_with_heavy_blank_tail_never_reaches_repo(db):
    """Приемка «сломай» PR 1780: подмененный текст с тысячами пустых строк в конце тяжел только до их снятия, а в файл
    пишется уже без них. Не сверенный текст в репозиторий не уходит."""
    gh = FakeGitHub()
    cid = make_client(db, slug="acme", site=SITE, site_daily_limit=2)
    db.execute(text("UPDATE site SET engine = 'static' WHERE client_id = :c"), {"c": cid})
    db.commit()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, {**FORMAT, "generator": "custom", "body": "markdown", "dir": "blog"}, None)
    md = "Первый абзац статьи про кухни и размеры, длиннее сорока знаков."
    r = c.import_article(db, cid, c.ImportedArticle(
        slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=mdrender.render_markdown(md), body_md=md,
        content_sha256=sha("kak-vybrat-tail"), merge_sha=MERGE), now=T0)
    db.commit()
    approve(db, cid, r.article_id)
    db.execute(text("UPDATE article SET body_md = :m WHERE id = :a"),
               {"m": "НЕСОГЛАСОВАННЫЙ ТЕКСТ" + "\n" * 3001, "a": r.article_id})
    db.commit()
    Env(db, gh).run()
    p = row(db, r.article_id)
    assert p.status == "failed" and "markdown_hash_mismatch" in p.last_reason
    assert gh.writes() == [] and not gh.prs


def test_owner_edited_title_is_checked_against_merged_file(db):
    """Issue #589, п. 1: правка заголовка в PR не дает ложного «не вышло»; вышла не согласованная версия."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    data = gh.branches["echo/kak-vybrat"]["files"][PATH]
    gh.owner_edit(1, PATH, data.replace("Как выбрать кухню".encode(), "Кухня: выбор".encode(), 1))
    gh.merge(1)
    env.go_live(title="Кухня: выбор: таблица размеров")
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "published" and p.last_reason == "owner_edited"
    assert p.published_sha256 is None and p.needs_human
    assert env.page.calls[-1][1] == "Кухня: выбор: таблица размеров"


def test_foreign_files_in_merged_pr_go_to_human(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    gh.foreign_file(".github/workflows/x.yml", b"x", branch="echo/kak-vybrat")
    gh.merge(1)
    env.go_live()
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "pr_files_foreign" and p.needs_human


def test_closed_pr_fails_and_manual_retry_opens_new_round(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    gh.close(1)
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "failed" and p.last_reason == "pr_closed_unmerged" and p.needs_human
    assert c.retry_failed(db, cid, p.id, user_id=None, role="client", now=env.clock())
    db.commit()
    assert row(db, aid).repo_round == 1
    env.run(minutes=1)
    p = row(db, aid)
    assert p.status == "awaiting" and p.external_id == "2" and gh.prs[2]["head"] == "echo/kak-vybrat-r1"


def test_pr_open_alert_at_7_days_and_failed_at_14(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    env.run(days=7, minutes=1)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "pr_open_7d" and p.needs_human
    env.run(days=7, minutes=1)
    p = row(db, aid)
    assert p.status == "failed" and p.last_reason == "pr_open_14d" and p.maybe_posted


def test_merged_but_not_live_alerts_then_fails(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    gh.merge(1, at=(env.clock() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    env.run(hours=49)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_not_live_48h" and p.needs_human
    env.run(days=6)
    assert row(db, aid).status == "failed" and row(db, aid).last_reason == "merged_not_live_7d"


def test_open_pr_limit_holds_fourth_article(db):
    cid, gh = setup_client(db, internal=True)
    ids = [new_article(db, cid, slug="statya-%d" % i, body="t%d" % i) for i in range(4)]
    env = Env(db, gh)
    for _ in range(6):  # предел 2 в сутки: за трое суток ушли бы все 4, держит предел открытых PR
        env.run(hours=13)
    assert len(gh.prs) == 3
    statuses = sorted(row(db, a).status for a in ids)
    assert statuses == ["awaiting", "awaiting", "awaiting", "pending"]
    gh.merge(1)
    env.go_live(slug="statya-0", title="Как выбрать кухню: таблица размеров")
    env.run(minutes=31)
    env.run(minutes=1)
    assert len(gh.prs) == 4


def test_unknown_after_broken_pr_create_is_reconciled_to_awaiting(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    gh.fail.append(("POST", r"/pulls$", 502))
    env = Env(db, gh)
    env.run()
    assert row(db, aid).status == "unknown" and not gh.prs
    gh.fail.clear()
    env.run(minutes=11)  # сверка: свой PR не найден -> повтор, PR один
    env.run(minutes=11)
    p = row(db, aid)
    assert p.status == "awaiting" and len(gh.prs) == 1 and p.external_id == "1"


# ---------- без доступа и смена репозитория ----------

def test_access_removed_while_awaiting_checks_address_only(db):
    """Issue #589, п. 2: без доступа версия не сверяется: version_unchecked и пустой published_sha256."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    repo_access.revoke(db, cid, None)
    gh.merge(1)
    env.go_live()
    calls = len(gh.calls)
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "published" and p.last_reason == "version_unchecked" and p.published_sha256 is None
    assert len(gh.calls) == calls  # токена нет: к GitHub не ходим


def test_access_removed_and_page_never_appears_fails_after_7_days(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    repo_access.revoke(db, cid, None)
    env.run(days=7, minutes=1)
    assert row(db, aid).status == "failed" and row(db, aid).last_reason == "awaiting_no_access_7d"


def test_repo_changed_does_not_use_old_pr_number(db):
    """Issue #589, п. 4: номер PR из строки относится к прежнему репозиторию: только проверка адреса."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    other = FakeGitHub(repo="acme-web/other")
    repo_access.connect(db, repo_access.Checker(transport=other.transport()), cid, None, "acme-web/other", TOKEN,
                        consent=True, limit=False)
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    env.source = LiveSource(SECRET, github_transport=other.transport(), live_check=Address())
    env.go_live()
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "published" and p.last_reason == "version_unchecked"
    assert not [x for x in other.calls if "/pulls/" in x[1]]


# ---------- доступ, выбор площадки ----------

def test_needs_action_access_waits_and_does_not_fall_back_to_blog(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    gh.fail.append(("PUT", r"/contents/", 401))
    env = Env(db, gh)
    env.run()
    p = row(db, aid)
    assert p.status == "failed" and "token_invalid" in p.last_reason
    acc = db.scalar(select(RepoAccess).where(RepoAccess.client_id == cid).execution_options(populate_existing=True))
    assert acc.status == "needs_action" and acc.reason == "token_invalid"
    assert env.source.get(db, cid, "site") is None
    assert site_target(db, cid) == {"ready": False, "kind": "repo", "reason": "needs_attention"}


def test_site_target_and_source_need_confirmed_format(db):
    cid, gh = setup_client(db, confirm=False)
    assert repo_access.state(db, cid) == "no_format"
    assert LiveSource(SECRET, github_transport=gh.transport()).get(db, cid, "site") is None
    assert site_target(db, cid)["reason"] == "format_pending"
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    assert site_target(db, cid) == {"ready": True, "kind": "repo", "reason": None}
    adapter = LiveSource(SECRET, github_transport=gh.transport()).get(db, cid, "site")
    assert adapter is not None and adapter.target() == TARGET


def test_still_current_follows_the_connected_repository(db):
    """Решение 1429: заменили репозиторий или клиент выбрал поддомен: открытый раньше адаптер статью не берет."""
    cid, gh = setup_client(db)
    src = LiveSource(SECRET, github_transport=gh.transport())
    adapter = src.get(db, cid, "site")
    assert src.still_current(db, cid, "site", adapter)
    db.execute(text("UPDATE site SET blog_place = 'subdomain', blog_url = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    db.expire_all()
    assert not src.still_current(db, cid, "site", adapter)
    db.execute(text("UPDATE site SET blog_place = NULL WHERE client_id = :c"), {"c": cid})
    db.execute(text("UPDATE repo_access SET repo = 'acme-web/other' WHERE client_id = :c"), {"c": cid})
    db.commit()
    db.expire_all()
    assert not src.still_current(db, cid, "site", adapter)


def test_wordpress_access_still_wins(db):
    cid, gh = setup_client(db)
    db.execute(text("UPDATE site SET engine = 'wordpress' WHERE client_id = :c"), {"c": cid})
    db.commit()
    assert wp_credentials.get(db, cid) is None
    assert LiveSource(SECRET, github_transport=gh.transport()).get(db, cid, "site").platform == "repo"


def test_address_not_answered_waits_without_slug_taken(db):
    """Issue #589, п. 3."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh, address=Address(live_page.NOT_READY))
    env.run()
    p = row(db, aid)
    assert p.status == "pending" and "slug_taken" not in (p.last_reason or "") and not gh.writes()


def test_resolve_awaiting_by_human(db):
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    Env(db, gh).run()
    p = row(db, aid)
    with pytest.raises(c.ContentError):
        c.resolve_awaiting(db, cid, p.id, "published", user_id=None, role="client", now=p.updated_at, url="http://x")
    assert c.resolve_awaiting(db, cid, p.id, "published", user_id=None, role="client", now=p.updated_at,
                              url=SITE + "/blog/kak-vybrat/")
    db.commit()
    p = row(db, aid)
    assert p.status == "published" and p.published_sha256 is None and p.last_reason == "human:published"


# ---------- доступ: хранение ----------

def test_connect_needs_consent_and_stores_only_ciphertext(db):
    cid = make_client(db, slug="acme2", site=SITE)
    gh = FakeGitHub()
    checker = repo_access.Checker(transport=gh.transport())
    with pytest.raises(repo_access.ConnectError) as e:
        repo_access.connect(db, checker, cid, None, REPO, TOKEN, consent=False, limit=False)
    assert e.value.code == "consent_required"
    repo_access.connect(db, checker, cid, None, "https://github.com/acme-web/site", TOKEN, consent=True, limit=False)
    acc = repo_access.get(db, cid)
    assert acc.repo == REPO and TOKEN.encode() not in bytes(acc.token_enc) and acc.token_last4 == TOKEN[-4:]
    view = repo_access.view(acc, repo_access.state(db, cid))
    assert TOKEN not in str(view) and view["token_mask"] == "…" + TOKEN[-4:]
    assert gh.writes() == []  # проверка только чтением
    gh.archived = True
    with pytest.raises(repo_access.ConnectError) as e:
        repo_access.connect(db, checker, cid, None, REPO, TOKEN, consent=True, limit=False)
    assert e.value.code == "archived"
    assert repo_access.load(db, cid) is None  # формат не подтвержден


def test_format_must_be_on_site_host_and_site_change_erases(db):
    cid, gh = setup_client(db, confirm=False)
    from echo_api.publishing.repo_format import FormatError
    with pytest.raises(FormatError):
        repo_access.set_format(db, cid, {**FORMAT, "url": "https://other.example/blog/{slug}/"}, None)
    db.rollback()
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    assert repo_access.load(db, cid).repo == REPO
    assert not repo_access.on_site_changed(db, cid, SITE + "/", None)
    assert repo_access.on_site_changed(db, cid, "https://new.example", None)
    db.commit()
    acc = repo_access.get(db, cid)
    assert acc.status == "revoked" and acc.token_enc is None and acc.format is None and acc.reason == "site_changed"


def test_rewrap_keeps_token_readable(db):
    cid, _ = setup_client(db)
    assert repo_access.rewrap_all(db) == (0, 0)
    assert repo_access.load(db, cid).token == TOKEN


def test_access_row_blocks_account_merge():
    from echo_api.auth_service import BLOCK, MERGE_RULES
    assert MERGE_RULES["repo_access"] == BLOCK


def test_publisher_audit_and_site_row(db):
    cid, gh = setup_client(db)
    new_article(db, cid)
    Env(db, gh).run()
    assert db.scalar(select(Publication.status).where(Publication.client_id == cid)) == "awaiting"
    assert db.scalar(select(Site.engine).where(Site.client_id == cid)) == "static"


# ---------- админка: формат ----------

def test_admin_sets_format_and_sees_no_token(admin, db, monkeypatch):  # noqa: F811
    asked = []  # после подтверждения формата проверяем, дойдут ли правки до сайта (Issue #1584)
    monkeypatch.setattr("echo_api.repo_reach.check_later", asked.append)
    cid, _ = setup_client(db, confirm=False)
    h = {"Origin": ORIGIN}
    r = admin.get("/api/admin/clients/%s/repo-access" % cid)
    assert r.status_code == 200 and r.json()["status"] == "no_format" and "token_mask" not in r.json()
    bad = admin.put("/api/admin/clients/%s/repo-access/format" % cid, headers=h,
                    json={"format": {**FORMAT, "dir": "../x"}})
    assert bad.status_code == 422 and bad.json() == {"error": "format", "code": "format_dir"} and asked == []
    ok = admin.put("/api/admin/clients/%s/repo-access/format" % cid, headers=h,
                   json={"format": FORMAT, "html_checked": True})
    assert asked == [cid] and ok.status_code == 200 and ok.json()["status"] == "active" and TOKEN not in ok.text
    assert admin.get("/api/admin/clients/not-a-uuid/repo-access").status_code == 404


def test_backup_check_reads_repo_token(db):
    from echo_api import backup_check
    from echo_api.database import session_factory
    setup_client(db)
    with session_factory()() as s:
        out = backup_check.check(s)
        s.rollback()
    assert list(out["repo_token"]) == [1, 0]


# ---------- приемка «сломай» PR 596: блокеры и живые мутации ----------

class SiteHtml:
    """Настоящий live_page.check на поддельном сайте: url -> html (200), иначе 404."""

    def __init__(self):
        self.pages = {}

    def factory(self, hosts):
        pages = self.pages

        class F:
            def get(self, url, limit):
                from types import SimpleNamespace
                if url in pages:
                    return SimpleNamespace(status=200, url=url, text=pages[url])
                return SimpleNamespace(status=404, url=url, text="")
        return F()

    def __call__(self, url, title="", fragment=""):
        return live_page.check(url, title, fragment, fetcher_factory=self.factory)


HOME = "<html><head><title>Главная</title></head><body><h1>Главная</h1><p>Совсем другое</p></body></html>"


def access_row(db, cid):
    return db.scalar(select(RepoAccess).where(RepoAccess.client_id == cid).execution_options(populate_existing=True))


def test_repo_moved_marks_access_needs_action(db):
    """Б1: 301 (репозиторий перенесен) переводит доступ в needs_action, а не падает на ограничении базы."""
    cid, gh = setup_client(db)
    new_article(db, cid)
    gh.fail.append(("PUT", r"/contents/", 301))
    env = Env(db, gh)
    env.run()
    acc = access_row(db, cid)
    assert acc.status == "needs_action" and acc.reason == "repo_moved"
    assert env.source.get(db, cid, "site") is None and site_target(db, cid)["ready"] is False


@pytest.mark.parametrize("case", ["block_title", "file_deleted"])
def test_unreadable_merged_title_never_publishes_on_foreign_page(db, case):
    """Б2: заголовок слитого файла не прочитан, по адресу чужая страница (главная, SPA): не «вышло»."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.page = SiteHtml()
    env.run()
    if case == "block_title":
        data = gh.branches["echo/kak-vybrat"]["files"][PATH]
        first = data.split(b"\n")[1]
        gh.owner_edit(1, PATH, data.replace(first, "title: >-\n  Кухня, выбор".encode(), 1))
        gh.merge(1)
    else:
        gh.merge(1)
        del gh.branches["main"]["files"][PATH]
    env.page.pages[SITE + "/blog/kak-vybrat/"] = HOME
    env.run(minutes=31)
    p = row(db, aid)
    assert p.status == "awaiting" and p.published_at is None


def test_follow_never_checks_page_without_title(db):
    cid, gh = setup_client(db)
    new_article(db, cid)
    env = Env(db, gh)
    env.run()
    data = gh.branches["echo/kak-vybrat"]["files"][PATH]
    gh.owner_edit(1, PATH, data.replace(data.split(b"\n")[1], b"title: |\n  x", 1))
    gh.merge(1)
    env.run(minutes=31)
    assert env.page.calls and all(title for _, title, _ in env.page.calls)


class FollowingFake:
    """Адаптер с follow, который вернул «вышло» без awaiting (ошибка адаптера): защита по умолчанию (M9)."""
    platform, channel, auto_reconcile = "repo", "site", True

    def __init__(self):
        self.found = False

    def target(self):
        return TARGET

    def ready(self):
        return ""

    def publish(self, item):
        from echo_api.publishing.base import Published
        return Published("7", SITE + "/blog/%s/" % item.slug, "publish")

    def follow(self, item, external_id):
        raise AssertionError("не вызывается")

    def close(self):
        pass


def test_follow_adapter_without_awaiting_is_not_published(db):
    """M9."""
    from test_publisher import Source
    cid, _ = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, FakeGitHub())
    env.source = Source(site=FollowingFake())
    env.run()
    p = row(db, aid)
    assert p.status == "unknown" and p.last_reason == "published_without_awaiting" and p.needs_human


def test_lost_pr_response_is_reconciled_to_awaiting_with_one_pr(db):
    """M12: GitHub создал PR, ответ потерян (502): unknown, сверка находит свой PR -> awaiting."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    gh.fail_after.append(("POST", r"/pulls$", 502))
    env = Env(db, gh)
    env.run()
    assert row(db, aid).status == "unknown" and len(gh.prs) == 1
    gh.fail_after.clear()
    env.run(minutes=11)
    p = row(db, aid)
    assert p.status == "awaiting" and p.external_id == "1" and p.last_reason == "awaiting_merge"
    assert len(gh.prs) == 1 and p.repo_blob_sha


def test_restored_database_finds_pr_and_follows_during_hold(db):
    """M13 и M3: после восстановления базы сверка окна находит PR (awaiting), слежение идет и при запрете."""
    from test_publisher_restore import restore, snapshot

    from echo_api.models import PublisherGuard
    cid, gh = setup_client(db)
    env = Env(db, gh)
    env.run()  # запуск до копии
    aid = new_article(db, cid)
    snap = snapshot(db)
    env.run(hours=1)
    assert row(db, aid).status == "awaiting" and len(gh.prs) == 1
    restore(db, snap)
    env.run(hours=25)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "restore_awaiting" and len(gh.prs) == 1
    db.expire_all()
    assert db.get(PublisherGuard, 1).hold_since is not None
    gh.merge(1)
    env.go_live()
    env.run(minutes=31)
    assert row(db, aid).status == "published" and len(gh.prs) == 1


def test_awaiting_counts_toward_daily_limit(db):
    """M15: открытый PR занимает место в пределе статей за сутки."""
    cid, gh = setup_client(db, internal=True)
    for i in range(3):
        new_article(db, cid, slug="s-%d" % i, body="b%d" % i)
    env = Env(db, gh)
    for _ in range(3):
        env.run(minutes=1)
        # сам статус awaiting держит место, а не только отметка «пост мог выйти»
        db.execute(text("UPDATE publication SET maybe_posted = false WHERE status = 'awaiting'"))
        db.commit()
    assert len(gh.prs) == 2


def test_needs_action_does_not_fall_back_to_enabled_blog(db):
    """M37 (решение 120): даже при готовом блоге на поддомене строки ждут доступ."""
    from echo_api.blog import blog_channel_for
    from echo_api.models import ClientBlog, now
    cid, gh = setup_client(db)
    db.add(ClientBlog(client_id=cid, host="blog.acme.example", verify_token="a" * 32, verified_at=now(),
                      description="О кухнях", metrika_id=12345678))
    db.commit()
    assert blog_channel_for(db, cid) is not None
    repo_access.mark_problem(db, cid, REPO, "forbidden")
    assert LiveSource(SECRET, github_transport=gh.transport()).get(db, cid, "site") is None
    repo_access.revoke(db, cid, None)
    assert LiveSource(SECRET, github_transport=gh.transport()).get(db, cid, "site") is not None  # отключил: блог


def test_site_change_through_api_erases_repo_access(web, db, gw):
    """M21: смена хоста сайта в кабинете стирает доступ и формат."""
    from helpers import sign_in
    sign_in(web)
    h = {"Origin": ORIGIN}
    assert web.put("/api/site", json={"url": "acme.example", "engine": "unknown"}, headers=h).status_code == 200
    cid = db.scalar(select(Site.client_id))
    gh = FakeGitHub()
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False)
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    assert web.put("/api/site", json={"url": "acme.example", "engine": "unknown"}, headers=h).status_code == 200
    assert access_row(db, cid).status == "active"
    assert web.put("/api/site", json={"url": "other.example", "engine": "unknown"}, headers=h).status_code == 200
    acc = access_row(db, cid)
    assert acc.status == "revoked" and acc.reason == "site_changed" and acc.token_enc is None and acc.format is None


def test_rewrap_main_includes_repo_tokens(db, monkeypatch, capsys):
    """M26."""
    from echo_api import rewrap
    setup_client(db)
    seen = []
    real = repo_access.rewrap_all
    monkeypatch.setattr(repo_access, "rewrap_all", lambda s: seen.append(1) or real(s))
    assert rewrap.main() == 0 and seen == [1]


def test_awaiting_counts_as_site_changed_for_baseline(db):
    """M27: открытый PR со статьей это уже начатое изменение сайта (исходный срез «до» нельзя запечатать)."""
    from echo_api import site_baseline as sb
    cid, gh = setup_client(db)
    new_article(db, cid)
    assert not sb.site_changed(db, cid)
    Env(db, gh).run()
    db.execute(text("UPDATE publication SET maybe_posted = false WHERE status = 'awaiting'"))  # сам статус
    db.commit()
    assert sb.site_changed(db, cid)


def test_foreign_files_fail_after_7_days(db):
    """Ж5."""
    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    gh.foreign_file(".github/workflows/x.yml", b"x", branch="echo/kak-vybrat")
    gh.merge(1, at=(env.clock() + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    env.run(minutes=31)
    assert row(db, aid).last_reason == "pr_files_foreign"
    env.run(days=7, hours=1)
    p = row(db, aid)
    assert p.status == "failed" and p.last_reason == "pr_files_foreign_7d"


def test_open_pr_limit_does_not_hold_channel_variants(db):
    """Ж2 и M16: предел открытых PR держит только строки сайта, анонс вышедшей статьи в канал идет."""
    from test_publisher import FakeChannel, Platform, consent, variant

    from echo_api.models import Article
    cid, gh = setup_client(db, internal=True)
    first = new_article(db, cid, slug="pervaya", body="p", variants=(variant(),))
    env = Env(db, gh, page_ok=lambda url: True)
    env.run()
    gh.merge(1)
    env.go_live(slug="pervaya")
    env.run(minutes=31)
    assert row(db, first).status == "published"
    ids = [new_article(db, cid, slug="s-%d" % i, body="b%d" % i) for i in range(4)]
    tg = FakeChannel(Platform(), channel="tg", target="tg:@acme")
    repo_source = env.source

    class Both:
        def get(self, db_, client_id, channel):
            return tg if channel == "tg" else repo_source.get(db_, client_id, channel)
    env.source = Both()
    for _ in range(4):  # три PR за двое суток, четвертая статья ждет предел открытых PR
        env.run(hours=13)
    assert len(gh.prs) == 4 and sorted(row(db, a).status for a in ids).count("pending") == 1
    # анонс первой статьи идет после строки сайта ждущей статьи (порядок захвата), предел PR его не держит
    db.execute(text("UPDATE article SET publish_after = :t WHERE id = :a"), {"t": env.clock(), "a": first})
    db.commit()
    from echo_api.models import ArticleVariant
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == first))
    assert c.approve_variant(db, cid, first, "tg", var.content_sha256, role="client", now=env.clock(),
                             user_id=consent(db, cid, "tg:@acme"))
    db.commit()
    assert pub(db, first, channel="tg").status == "pending"
    env.run(minutes=1)
    assert pub(db, first, channel="tg").status == "published" and db.get(Article, first) is not None


def test_merged_owner_edit_held_by_our_deploy_waits_without_deadlines(db):
    """Решение 895, часть 5в: правка владельца в слитом PR, которую держит наша выкладка (repo_blob_approval pending),
    дает merged_held без needs_human; сроки 48 часов и 7 суток идут от решения человека."""
    from echo_api.models import RepoBlobApproval, now

    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    data = gh.branches["echo/kak-vybrat"]["files"][PATH]
    edited = data.replace("Как выбрать кухню".encode(), "Кухня: выбор".encode(), 1)
    gh.owner_edit(1, PATH, edited)
    gh.merge(1, at=T0.strftime("%Y-%m-%dT%H:%M:%SZ"))  # часы теста свои, слияние по ним же
    db.add(RepoBlobApproval(client_id=cid, repository_id=7, path=PATH, base_sha="",
                            blob_sha=blob_sha(edited), state="pending", first_seen_at=now(), last_seen_at=now()))
    db.commit()
    env.run(hours=47)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_held" and not p.needs_human
    # человек одобрил: сроки от решения
    db.execute(text("UPDATE repo_blob_approval SET state = 'approved', decided_at = :t"), {"t": env.clock()})
    db.commit()
    env.run(hours=47)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_waiting_live" and not p.needs_human
    env.run(hours=2)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_not_live_48h" and p.needs_human


def test_merged_owner_edit_held_only_by_own_path(db):
    """Решение 1006, Д6: тот же blob по другому пути (копия файла) статью не держит."""
    from echo_api.models import RepoBlobApproval, now

    cid, gh = setup_client(db)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    data = gh.branches["echo/kak-vybrat"]["files"][PATH]
    edited = data.replace("Как выбрать кухню".encode(), "Кухня: выбор".encode(), 1)
    gh.owner_edit(1, PATH, edited)
    gh.merge(1)
    db.add(RepoBlobApproval(client_id=cid, repository_id=7, path="src/content/blog/kopiya.md", base_sha="",
                            blob_sha=blob_sha(edited), state="pending", first_seen_at=now(), last_seen_at=now()))
    db.commit()
    env.run(hours=1)
    assert row(db, aid).last_reason == "merged_waiting_live"


def _held_article(db, *, fmt=FORMAT, path=PATH):
    from echo_api.models import RepoBlobApproval, now

    cid, gh = setup_client(db, fmt=fmt)
    aid = new_article(db, cid)
    env = Env(db, gh)
    env.run()
    data = gh.branches["echo/kak-vybrat"]["files"][path]
    edited = data.replace("Как выбрать кухню".encode(), "Кухня: выбор".encode(), 1)
    gh.owner_edit(1, path, edited)
    gh.merge(1, at=env.clock().strftime("%Y-%m-%dT%H:%M:%SZ"))
    db.add(RepoBlobApproval(client_id=cid, repository_id=7, path=path, base_sha="", blob_sha=blob_sha(edited),
                            state="pending", first_seen_at=now(), last_seen_at=now()))
    db.commit()
    return aid, env


def test_merged_held_with_deploy_queue_path(db):
    """Хвост приемки PR 1006 (Issue #993): очередь выкладки знает только пути `blog/<slug>.md` (site_blog.blog_path,
    echo-ai-blog с каталогом `blog` в .echo-ai.json); строка очереди по такому пути держит публикацию."""
    from echo_api import site_blog

    path = "blog/kak-vybrat.md"
    assert site_blog.blog_path(path) and not site_blog.blog_path(PATH)
    aid, env = _held_article(db, fmt=dict(FORMAT, dir="blog"), path=path)
    env.run(hours=1)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_held" and not p.needs_human


def test_release_after_48h_clears_needs_human(db):
    """Хвост приемки PR 1006 (Issue #993): «Выпустить» после merged_held_48h снимает «нужен человек»; сроки от
    решения."""
    aid, env = _held_article(db)
    env.run(hours=49)
    assert row(db, aid).last_reason == "merged_held_48h" and row(db, aid).needs_human
    db.execute(text("UPDATE repo_blob_approval SET state = 'approved', decided_at = :t"), {"t": env.clock()})
    db.commit()
    env.run(hours=1, minutes=1)   # следующая проверка строки (раз в час)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_waiting_live" and not p.needs_human
    env.run(hours=46)
    assert row(db, aid).last_reason == "merged_waiting_live" and not row(db, aid).needs_human
    env.run(hours=2)
    p = row(db, aid)
    assert p.last_reason == "merged_not_live_48h" and p.needs_human


def test_release_does_not_clear_other_needs_human(db):
    """Одобрение файла снимает только «нужен человек» ожидания этого файла, не другую причину строки."""
    aid, env = _held_article(db)
    env.run(hours=1)
    db.execute(text("UPDATE publication SET needs_human = true, last_reason = 'pr_files_foreign' "
                    "WHERE article_id = :a"), {"a": aid})
    db.execute(text("UPDATE repo_blob_approval SET state = 'approved', decided_at = :t"), {"t": env.clock()})
    db.commit()
    env.run(hours=1, minutes=1)
    p = row(db, aid)
    assert p.needs_human and p.last_reason == "pr_files_foreign"


@pytest.mark.parametrize("later", ["approved", "rejected"])
def test_later_of_two_decisions_on_one_version_wins(db, later):
    """Хвост приемки PR 1006 (Issue #993): две строки очереди с одной версией файла (разный выложенный blob) — действует
    позднее решение человека, а не раннее."""
    from echo_api.models import RepoBlobApproval

    aid, env = _held_article(db)
    env.run(hours=1)
    first = "rejected" if later == "approved" else "approved"
    t1 = env.clock()
    db.execute(text("UPDATE repo_blob_approval SET state = :s, decided_at = :t"), {"s": first, "t": t1})
    blob = db.scalar(select(RepoBlobApproval.blob_sha))
    cid = db.scalar(select(RepoBlobApproval.client_id))
    db.add(RepoBlobApproval(client_id=cid, repository_id=7, path=PATH, base_sha="a" * 40, blob_sha=blob, state=later,
                            first_seen_at=t1, last_seen_at=t1, decided_at=t1 + timedelta(minutes=10)))
    db.commit()
    env.run(hours=1, minutes=1)
    p = row(db, aid)
    if later == "rejected":
        assert p.status == "failed" and p.last_reason == "merged_held_rejected"
    else:
        assert p.status == "awaiting" and p.last_reason == "merged_waiting_live"


def test_merged_held_48h_needs_human_and_alert(db):
    """Решение 1006, С1 приемки «сломай»: файл ждет решения 48 часов -> «нужен человек» с оповещением, но не failed."""
    aid, env = _held_article(db)
    env.run(hours=49)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_held_48h" and p.needs_human
    assert any("держит этот файл 48 часов" in m for m in env.alerts), list(env.alerts)
    env.run(days=8)
    p = row(db, aid)
    assert p.status == "awaiting" and p.last_reason == "merged_held_48h"


def test_merged_held_rejected_fails_at_once(db):
    """Решение 1006, Н2 приемки «сломай»: отказ человека по правке владельца, статья с правкой не выйдет: failed."""
    aid, env = _held_article(db)
    env.run(hours=1)
    db.execute(text("UPDATE repo_blob_approval SET state = 'rejected', decided_at = :t"), {"t": env.clock()})
    db.commit()
    env.run(hours=1)
    p = row(db, aid)
    assert p.status == "failed" and p.last_reason == "merged_held_rejected" and p.needs_human and not p.maybe_posted
