"""Дойдет ли правка страницы до сайта (Issue #1584): правила проверки на поддельных GitHub и сайте."""
import base64
import re
from datetime import UTC, datetime
from urllib.parse import unquote

import httpx
import pytest
from fake_github import TOKEN

from echo_api.publishing import live_page
from echo_api.publishing.github_repo import GitHubClient, blob_sha
from echo_api.publishing.repo_detect import DetectError
from echo_api.publishing.repo_format import RepoFormat
from echo_api.publishing.repo_reach import examine, slug_by_path

SITE = "https://example.com"
DIR = "src/content/blog"
FMT = RepoFormat.parse({"generator": "astro", "dir": DIR, "file": "{slug}.md", "url": SITE + "/blog/{slug}/",
                        "fields": {"title": "title", "description": "description", "date": "pubDate"}}, SITE)
NOW = datetime(2026, 12, 24, tzinfo=UTC)


def article(title, description="Описание страницы", body="Первый абзац статьи о размерах кухни."):
    return ("---\ntitle: %s\ndescription: %s\npubDate: 2026-01-01\n---\n\n%s\n" % (title, description, body)).encode()


class Repo:
    """versions: коммит или ветка -> {путь: байты}; commits: свежие первыми."""

    def __init__(self, files, commits=()):
        self.versions = {"main": files}
        self.commits, self.calls, self.status, self.truncated = list(commits), [], 200, False

    def handle(self, request):
        path = unquote(request.url.path)
        self.calls.append((request.method, path, dict(request.url.params)))
        rest = path.removeprefix("/repos/acme/site")
        if self.status != 200:
            return httpx.Response(self.status, json={})
        if rest == "":
            return httpx.Response(200, json={"default_branch": "main"})
        if rest == "/git/trees/main":
            return httpx.Response(200, json={"truncated": self.truncated, "tree": [
                {"path": p, "type": "blob", "sha": blob_sha(d)} for p, d in self.versions["main"].items()]})
        if rest == "/commits":
            return httpx.Response(200, json=[{"sha": c["sha"]} for c in self.commits])
        if m := re.fullmatch(r"/commits/(\w+)", rest):
            return httpx.Response(200, json=next(c for c in self.commits if c["sha"] == m.group(1)))
        if rest.startswith("/contents/"):
            data = self.versions[request.url.params["ref"]].get(rest.removeprefix("/contents/"))
            if data is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"type": "file", "encoding": "base64", "size": len(data),
                                             "sha": blob_sha(data), "content": base64.b64encode(data).decode()})
        return httpx.Response(404, json={})


def edited(repo, slug, before, after):
    """В основной ветке файл уже новый, до коммита был прежним."""
    path = "%s/%s.md" % (DIR, slug)
    repo.versions["main"][path] = after
    repo.versions["p1"] = {path: before}
    repo.commits.append({"sha": "c1", "parents": [{"sha": "p1"}], "files": [
        {"filename": path, "status": "modified", "sha": blob_sha(after)}]})


def deleted(repo, slug):
    repo.commits.append({"sha": "c2", "parents": [{"sha": "p2"}], "files": [
        {"filename": "%s/%s.md" % (DIR, slug), "status": "removed", "sha": "0" * 40}]})


def run(repo, pages=None, site=None, gone=live_page.OK, texts=True):
    site = site or {}

    def head(url):
        title = site.get(url.removeprefix(SITE + "/blog/").strip("/"))
        return live_page.Head(live_page.OK if title else live_page.NOT_READY, (title or "") + " | Сайт", "")

    client = GitHubClient(TOKEN, "acme/site", transport=httpx.MockTransport(repo.handle), budget=20.0)
    try:
        return examine(client, FMT, pages, texts=texts, now=NOW, head=head, moved=lambda url, target: gone)
    finally:
        client.close()


def test_lida_nothing_reaches_the_site():
    """Исходников нет у большинства страниц, правка в ветке есть, а сайт показывает прежнее, удаленная открыта."""
    repo = Repo({})
    edited(repo, "novaya", article("Старый заголовок"), article("Новый текст в шапке"))
    deleted(repo, "lishnyaya")
    out = run(repo, {"novaya", "a", "b", "c"}, {"novaya": "Старый заголовок"}, gone="still_there")
    assert out == {"sources": "no", "match": "no", "updates": "no", "removals": "no", "pages": 4, "missing": 3,
                   "texts": True}


def test_healthy_site():
    repo = Repo({})
    edited(repo, "a", article("Старый заголовок"), article("Новый текст в шапке"))
    deleted(repo, "lishnyaya")
    out = run(repo, {"a"}, {"a": "Новый текст в шапке"})
    assert [out[k] for k in ("sources", "match", "updates", "removals")] == ["yes"] * 4


def test_nothing_to_judge_by_is_unknown():
    out = run(Repo({}), None)
    assert [out[k] for k in ("sources", "match", "updates", "removals")] == ["unknown"] * 4
    assert out["pages"] is None and out["missing"] is None


def test_silent_site_is_unknown():
    repo = Repo({})
    edited(repo, "a", article("Старый заголовок"), article("Новый текст в шапке"))
    deleted(repo, "lishnyaya")
    out = run(repo, {"a"}, {}, gone=live_page.NOT_READY)
    assert (out["match"], out["updates"], out["removals"]) == ("unknown", "unknown", "unknown")


def test_nested_titles_do_not_accuse():
    """Прежний заголовок внутри нового: по странице не понять, какой из них она показывает."""
    repo = Repo({})
    edited(repo, "a", article("Кухни"), article("Кухни на заказ"))
    assert run(repo, {"a"}, {"a": "Кухни"})["updates"] == "unknown"


def test_file_changed_again_is_not_judged():
    """После старого коммита файл меняли снова: сайт вправе не показывать ту версию."""
    repo = Repo({})
    edited(repo, "a", article("Старый заголовок"), article("Новый текст в шапке"))
    repo.versions["main"]["%s/a.md" % DIR] = article("Совсем свежий вариант")
    assert run(repo, {"a"}, {"a": "Старый заголовок"})["updates"] == "unknown"


def test_file_that_came_back_is_not_a_removal():
    repo = Repo({"%s/a.mdx" % DIR: article("Кухни")})
    deleted(repo, "a")
    assert run(repo, {"a"}, {}, gone="still_there")["removals"] == "unknown"


def test_truncated_tree_does_not_accuse():
    repo = Repo({})
    repo.truncated = True
    deleted(repo, "a")
    out = run(repo, {"a", "b"}, {}, gone="still_there")
    assert (out["sources"], out["missing"], out["removals"]) == ("unknown", None, "unknown")


def test_without_permission_texts_are_not_read():
    repo = Repo({})
    edited(repo, "a", article("Старый заголовок"), article("Новый текст в шапке"))
    out = run(repo, {"a"}, {"a": "Старый заголовок"}, texts=False)
    assert (out["match"], out["updates"], out["sources"]) == ("unknown", "unknown", "yes")
    assert not [c for c in repo.calls if "/contents/" in c[1]]


def test_only_reads_and_only_settled_history():
    repo = Repo({})
    run(repo, {"a"})
    assert {c[0] for c in repo.calls} == {"GET"}
    assert next(c[2] for c in repo.calls if c[1].endswith("/commits"))["until"] == "2026-12-21T00:00:00Z"


@pytest.mark.parametrize("status", [403, 404, 500])
def test_github_refusal_is_an_error_not_a_verdict(status):
    repo = Repo({})
    repo.status = status
    with pytest.raises(DetectError):
        run(repo, {"a"})


@pytest.mark.parametrize("path, slug", [
    (DIR + "/a.md", "a"), (DIR + "/a/index.mdx", "a"), (DIR + "/index.md", "index"), (DIR + "/A b.md", None),
    (DIR + "/x/y/index.md", None), (DIR + "/.md", None), ("other/a.md", None), (DIR + "/a.png", None),
    (DIR + "/" + "a" * 100_000 + ".md", None), (DIR + "/a\x00.md", None)])
def test_slug_by_path(path, slug):
    assert slug_by_path(FMT, path) == slug
