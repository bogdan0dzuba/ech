"""Предложение формата статьи по репозиторию сайта (этап 4а, Issue #754; решение 131, docs/SITE-REPO.md, раздел 3).

Поддельный GitHub (httpx.MockTransport) и поддельная живая проверка. Имен репозиториев клиентов здесь нет (решение 83).
"""
import json
import time

import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from test_admin_ai_keys import admin  # noqa: F401 - фикстура

from echo_api.publishing import live_page, repo_detect
from echo_api.publishing.github_repo import GitHubClient
from echo_api.publishing.repo_detect import DetectError, _filter_hit, push_workflows, suggest
from echo_api.publishing.repo_format import RepoFormat

SITE = "https://acme.example"
PKG = json.dumps({"name": "site", "dependencies": {"astro": "^5.0.0"}}).encode()
DEPLOY = b"""name: Deploy
on:
  push:
    branches: [main]
jobs:
  build:
    runs-on: ubuntu-latest
"""


def article(title="Kak vybrat", date="2026-11-01", extra=""):
    return ("---\ntitle: \"%s\"\ndescription: \"Opisanie\"\npubDate: %s\ndraft: false\n%s---\n\nText\n"
            % (title, date, extra)).encode()


def site(files=None, **over):
    gh = FakeGitHub()
    base = {"package.json": PKG, ".github/workflows/deploy.yml": DEPLOY,
            "src/content/blog/alpha.md": article("Alpha"), "src/content/blog/beta.md": article("Beta"),
            "src/content/blog/gamma.md": article("Gamma"), "src/content/docs/intro.md": article("Intro")}
    base.update(files or {})
    for path, data in base.items():
        if data is not None:
            gh.foreign_file(path, data)
    for k, v in over.items():
        setattr(gh, k, v)
    return gh


class Live:
    def __init__(self, ok=()):
        self.ok, self.calls = set(ok), []

    def __call__(self, url, title="", fragment=""):
        self.calls.append(url)
        return live_page.OK if url in self.ok else live_page.NOT_FOUND


def run(gh, live=None, site_url=SITE):
    client = GitHubClient(TOKEN, REPO, transport=gh.transport())
    try:
        return suggest(client, site_url, live_check=live or Live({SITE + "/blog/gamma/"}))
    finally:
        client.close()


def test_astro_blog_format_confirmed_by_live_page():
    gh = site()
    s = run(gh)
    assert s.format == {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md",
                        "url": SITE + "/blog/{slug}/",
                        "fields": {"title": "title", "description": "description", "date": "pubDate"},
                        "date_format": "date", "static": {"draft": False}, "body": "markdown"}
    assert s.warnings == []
    assert s.evidence["url_confirmed"] is True and s.evidence["deploy_workflows"] == ["deploy.yml"]
    assert s.evidence["dir"] == "src/content/blog" and s.evidence["files"] == {"md": 3}
    RepoFormat.parse(s.format, SITE)  # те же правила, что ручной ввод
    assert gh.writes() == []  # только чтение


def test_nothing_from_articles_leaks_into_answer():
    gh = site({"src/content/blog/gamma.md": article("Secret Title 123", extra="author: \"Ivan\"\n")})
    s = run(gh)
    text = json.dumps(s.to_json())
    assert "Secret Title" not in text and "Ivan" not in text and TOKEN not in text
    assert "author" in s.evidence["unfilled_keys"] and "unfilled_keys" in s.warnings


def test_index_md_layout_and_url_without_slash():
    gh = FakeGitHub()
    for p, d in {"package.json": PKG, "src/content/posts/one/index.md": article("One"),
                 "src/content/posts/two/index.md": article("Two", "2026-11-02T10:00:00Z"),
                 }.items():
        gh.foreign_file(p, d)
    s = run(gh, Live({SITE + "/posts/two"}))
    assert s.format["file"] == "{slug}/index.md" and s.format["url"] == SITE + "/posts/{slug}"
    assert "date_format_unclear" in s.warnings  # дата и дата-время вперемешку: решает админ
    assert "no_deploy_workflow" in s.warnings


def test_datetime_dates():
    gh = site({"src/content/blog/alpha.md": article("A", "2026-11-01T10:00:00Z"),
               "src/content/blog/beta.md": article("B", "\"2026-11-02T10:00:00.000Z\""),
               "src/content/blog/gamma.md": article("C", "2026-11-03 10:00")})
    assert run(gh).format["date_format"] == "datetime"


def test_not_astro_gives_no_format():
    gh = site({"package.json": json.dumps({"dependencies": {"next": "15"}}).encode()})
    s = run(gh)
    assert s.format is None and "not_astro" in s.warnings and s.evidence["generator"] is None
    assert s.evidence["url_confirmed"] is None  # адрес не проверялся: «нет данных», а не «не подтвержден»


def test_branch_name_filtered_and_workflow_counts():
    gh = site({".github/workflows/a%02d.yml" % i: b"on: workflow_dispatch\n" for i in range(12)})
    s = run(gh)
    assert s.evidence["branch"] == "main"
    assert s.evidence["workflows_total"] == 13 and s.evidence["workflows_read"] == 10
    assert s.evidence["deploy_workflows"] == ["deploy.yml"]  # похожие на сборку читаются первыми
    odd = FakeGitHub(default="main<script>")
    for p, d in {"package.json": PKG, "src/content/blog/a.md": article("A")}.items():
        odd.foreign_file(p, d)
    assert run(odd).evidence["branch"] is None


def test_mdx_majority_gives_no_format():
    gh = FakeGitHub()
    for p, d in {"package.json": PKG, "src/content/blog/a.mdx": article(), "src/content/blog/b.mdx": article(),
                 "src/content/blog/c.md": article()}.items():
        gh.foreign_file(p, d)
    s = run(gh)
    assert s.format is None and "mdx_majority" in s.warnings


def test_glob_base_outside_src_content():
    gh = FakeGitHub()
    config = b'const blog = defineCollection({ loader: glob({ pattern: "**/*.md", base: "./src/data/blog" }) });'
    for p, d in {"package.json": PKG, "src/content.config.ts": config, "src/data/blog/x.md": article("X"),
                 "src/data/blog/y.md": article("Y")}.items():
        gh.foreign_file(p, d)
    s = run(gh, Live({SITE + "/blog/y/"}))
    assert s.format["dir"] == "src/data/blog" and s.evidence["url_confirmed"] is True


def test_url_unconfirmed_still_suggests_and_warns():
    s = run(site(), Live())
    assert s.format["url"] == SITE + "/blog/{slug}/" and "url_unconfirmed" in s.warnings


def test_blog_preferred_over_bigger_collection():
    many = {"src/content/docs/d%d.md" % i: article("D%d" % i) for i in range(10)}
    assert run(site(many)).format["dir"] == "src/content/blog"


def test_no_title_key_gives_no_format():
    gh = FakeGitHub()
    for p, d in {"package.json": PKG, "src/content/blog/a.md": b"---\nname: A\n---\nx\n"}.items():
        gh.foreign_file(p, d)
    s = run(gh)
    assert s.format is None and "no_title_key" in s.warnings


def test_slug_key_in_frontmatter_used_for_probe_and_field():
    gh = site({"src/content/blog/gamma.md": article("G", extra="slug: \"g-slug\"\n"),
               "src/content/blog/alpha.md": article("A", extra="slug: a-slug\n"),
               "src/content/blog/beta.md": article("B", extra="slug: b-slug\n")})
    live = Live({SITE + "/blog/g-slug/"})
    s = run(gh, live)
    assert s.format["fields"]["slug"] == "slug" and s.evidence["url_confirmed"] is True


def test_deploy_on_any_branch_warns():
    gh = site({".github/workflows/deploy.yml": b"on: push\njobs: {}\n"})
    s = run(gh)
    assert "deploy_on_any_branch" in s.warnings and s.evidence["any_branch_workflows"] == ["deploy.yml"]


def test_no_articles_is_not_claimed_for_a_tree_read_in_part(monkeypatch):
    bare = {"src/content/%s.md" % p: None for p in ("blog/alpha", "blog/beta", "blog/gamma", "docs/intro")}
    assert run(site(bare)).evidence["no_articles"] is True and run(site()).evidence["no_articles"] is False
    monkeypatch.setattr(repo_detect, "MAX_TREE", 1)  # остальные файлы не прочитаны: статьи могли быть там
    assert run(site(bare)).evidence["no_articles"] is False


def test_truncated_tree_warns():
    s = run(site(tree_truncated=True))
    assert "tree_truncated" in s.warnings and s.format is not None


@pytest.mark.parametrize("code,expected", [(401, "token_invalid"), (404, "repo_not_found"), (301, "repo_moved"),
                                           (500, "unexpected")])
def test_access_problems(code, expected):
    gh = site()
    gh.fail.append(("GET", r"^/repos/%s$" % REPO, code))
    with pytest.raises(DetectError) as e:
        run(gh)
    assert e.value.code == expected


def test_rate_limit_is_detect_error():
    gh = site()
    gh.fail.append(("GET", r"/git/trees/", 429))
    with pytest.raises(DetectError) as e:
        run(gh)
    assert e.value.code == "github_rate_limited"  # предел GitHub отличается от нашего предела (429 rate_limited)


@pytest.mark.parametrize("text,default,ours", [
    (b"on:\n  push:\n    branches: [main]\n", ["w.yml"], []),
    (b"on:\n  push:\n    branches:\n      - 'main'\n", ["w.yml"], []),
    (b"on:\n  push:\n    branches: [dev]\n", [], []),
    (b"on: [push, pull_request]\n", ["w.yml"], ["w.yml"]),
    (b"on:\n  push:\n    tags: ['v*']\n", [], []),
    (b"on:\n  push:\n    branches-ignore: [main]\n", [], ["w.yml"]),  # наша ветка echo/* запускает сборку
    (b"on:\n  push:\n    branches-ignore: [dev]\n", ["w.yml"], ["w.yml"]),
    (b"on:\n  push:\n    branches-ignore: ['echo/**']\n", ["w.yml"], []),
    (b"on:\n  workflow_dispatch:\n  pull_request:\n    branches: [main]\n", [], []),
    (b"on:\n  push:\n    paths: ['src/**']\n", ["w.yml"], ["w.yml"]),
    (b"\"on\":\n  push:\n    branches: [ main ]\njobs:\n  push:\n    runs-on: x\n", ["w.yml"], []),
    (b"on:\n  push:\n    branches: ['**']\n", ["w.yml"], ["w.yml"]),
    (b"on:\n  push:\n    branches:\n      - \"**\"\n", ["w.yml"], ["w.yml"]),
    (b"on:\n  push:\n    branches: [main, 'echo/**']\n", ["w.yml"], ["w.yml"]),
    (b"on:\n  push:\n    branches: ['*']\n", ["w.yml"], []),  # * не проходит через /
    (b"on:\n  push:\n    branches: ['**', '!echo/**']\n", ["w.yml"], []),
    (b"on:\n  push: # build\n    branches: [main] # main only\n", ["w.yml"], []),
])
def test_push_workflows(text, default, ours):
    assert push_workflows({"w.yml": text.decode()}, "main") == (default, ours)


@pytest.mark.parametrize("text, default, ours", [
    # список [...] на нескольких строках (Ж из приемки PR 766)
    ("on:\n  push:\n    branches: [\n      main,\n      '**'\n    ]\n", ["w.yml"], ["w.yml"]),
    ("on:\n  push:\n    branches: [\n      main\n    ]\n", ["w.yml"], []),
    # события пунктами: push без фильтров
    ("on:\n  - push\n  - pull_request\n", ["w.yml"], ["w.yml"]),
    ("on: [\n  push,\n  workflow_dispatch\n]\n", ["w.yml"], ["w.yml"]),
    ("on:\n  - pull_request\n", [], []),
    # ветка с push в имени не событие
    ("on:\n  pull_request:\n    branches: [feature-push, push-fix]\n", [], []),
    # приемка 779, Б1: скобки внутри кавычек список не закрывают
    ("on:\n  push:\n    branches: ['**']\n    paths: [\n      'src/[a-z]*/**',\n      'astro.config.mjs'\n    ]\n",
     ["w.yml"], ["w.yml"]),
    ("on:\n  push:\n    branches: ['release/[0-9]*',\n      'echo/**']\n", [], ["w.yml"]),
    # кавычка закрывается на следующей строке, скобка внутри кавычек с `\\"`
    ("on:\n  push:\n    branches: ['a ]\n      b', main]\n", ["w.yml"], []),
    ("on:\n  push:\n    branches: [\"a\\\\\", main,\n      'echo/**']\n", ["w.yml"], ["w.yml"]),
    ("on:\n  push:\n    branches: [\"a\\\"]b\\\"\",\n      main]\n", ["w.yml"], []),
    # список в скобках на строке после ключа
    ("on:\n  push:\n    branches:\n      [main, 'echo/**']\n", ["w.yml"], ["w.yml"]),
    # Н1: push внутри фильтра другого события не событие; ключ в кавычках
    ("on:\n  pull_request:\n    branches: [push]\n", [], []),
    ("on:\n  push:\n    'branches': [main]\n", ["w.yml"], []),
    # пункты на отступе ключа (#781)
    ("on:\n  push:\n    branches:\n    - main\n    - 'echo/**'\n", ["w.yml"], ["w.yml"]),
    ("on:\n  push:\n    branches:\n    - main\n    paths:\n    - 'src/**'\n", ["w.yml"], []),
    # закрывающая скобка на отдельной строке, запятая после последнего пункта, CRLF
    ("on:\r\n  push:\r\n    branches: [\r\n      main,\r\n    ]\r\n", ["w.yml"], []),
])
def test_push_workflows_multiline(text, default, ours):
    unparsed = []
    assert push_workflows({"w.yml": text}, "main", None, unparsed) == (default, ours)
    assert unparsed == []


@pytest.mark.parametrize("text", [
    "on:\n  push:\n    branches: ['+']\n",  # Ж6: шаблоны, на которых падало регулярное выражение (500)
    "on:\n  push:\n    branches: ['[]']\n",
    "on:\n  push:\n    branches: ['[z-a]']\n",
    "on:\n  push:\n    paths: ['[z-a]']\n",
    "on: {push: {branches: [main]}}\n",  # запись не разобрана
    "on:\n  push:\n    branches: [main,\n",  # незакрытый список
    "on:\n  push:\n    branches: [main,\njobs:\n  b: [x]\n",  # Н2: незакрытый список не съедает jobs
    "on:\n  push:\n    branches:\n",  # ключ фильтра без значений
    "on:\n  push:\n    branches: [[main]]\n",  # вложенный список
    "on:\n  push:\n    branches: [src/[a-z]*]\n",  # скобки без кавычек
    "on:\n  push:\n    branches:\n      main\n",  # значение без `- ` на строке после ключа
    "on:\n  push: {branches: [main]}\n",
    # ссылка и якорь YAML (#781)
    "on:\n  pull_request:\n    branches: &br ['**']\n  push:\n    branches: *br\n",
    "on:\n  push:\n    branches:\n      - *br\n",
])
def test_push_workflows_unparsed(text):
    unparsed = []
    assert push_workflows({"w.yml": text, "ok.yml": "on:\n  push:\n    branches: [main]\n"},
                          "main", "src/content/blog/x.md", unparsed) == (["ok.yml"], [])
    assert unparsed == ["w.yml"]


@pytest.mark.parametrize("pattern, value, fits", [
    ("releases/*", "releases/10", True), ("releases/*", "releases/10/a", False),
    ("releases/**", "releases/10/a", True), ("**.md", "docs/a.md", True),
    ("v[0-9]+", "v112", True), ("v[0-9]+", "v", False),
    ("*-b*", "a-c-b", True), ("***", "a/b", True), ("*/**", "a/b/c", True), ("*/**", "a", False),
    ("a.c", "abc", False), ("[a-c]x", "bx", True), ("*+", "main", True),
    ("*main", "main", True), ("*****main", "main", True),
    # `?` это «ноль или один предыдущий знак», а не «любой знак» (Issue #2156)
    ("*.jsx?", "page.js", True), ("*.jsx?", "page.jsx", True), ("*.jsx?", "page.jsxx", False),
    ("*.jsx?", "page.jsy", False),
    ("a?b?", "", True), ("a?b?*", "zz", True), ("[ab]?c", "c", True), ("[ab]?c", "abc", False),
    ("*+", "", True), ("a+?", "", True), ("a+?", "aa", True),
    # `**/` подходит и без папки; примеры из шпаргалки GitHub по шаблонам
    ("**/README.md", "README.md", True), ("**/README.md", "js/README.md", True), ("**/README.md", "aREADME.md", False),
    ("docs/**/*.md", "docs/README.md", True), ("docs/**/*.md", "docs/a/markdown/file.md", True),
    ("docs/**/*.md", "docsREADME.md", False),
    ("**/docs/**", "docs/hello.md", True), ("**/docs/**", "space/docs/plan/space.doc", True),
    ("**/docs/**", "mydocs/a.md", False),
    ("**/*src/**", "a/src/app.js", True), ("**/*src/**", "my-src/code/js/app.js", True),
    ("**/*-post.md", "my-post.md", True), ("**/migrate-*.sql", "db/sept/migrate-v1.sql", True),
    ("**/**/a", "a", True), ("**/**/a", "b/c/a", True), ("docs/*", "docs/a/b.md", False),
    ("**.js", "src/js/app.js", True), ("docs**/a.md", "docsa.md", False),
])
def test_filter_patterns(pattern, value, fits):
    assert _filter_hit([pattern], value) is fits


@pytest.mark.parametrize("text", [
    "on:\n  push:\n    branches:\n" + "      - '%s!'\n" % ("**e" * 60) * 1400,
    "on:\n  push:\n    branches:\n" + "      - '%s'\n" % ("**?" * 60) * 100,
    "on:\n  push:\n    branches:\n" + "      - '%s'\n" % ("**?" * 6600),
    "on:\n  push:\n    branches:\n" + "      - '%s'\n" % ("a?" * 9900),
    "on:\n  push:\n    branches:\n" + "      - '%s'\n" % ("**/a?" * 3900),
    "on:\n  push:\n    branches: [\n" + "      '\n" * 30_000,
    "on:\n  push:\n    branches: [" + '"\\' * 300 + "\n" + "      a\n" * 30_000,
    "on:\n  push:\n    branches: [" + '"\\' * 100_000 + "\n",
])
def test_odd_workflow_does_not_hold_the_server(text):
    began = time.process_time()
    push_workflows({"%d.yml" % n: text for n in range(3)}, "b/%s" % ("azертy" * 40), "content/blog/x.md", [])
    assert time.process_time() - began < 3


def test_long_chain_of_optional_signs_is_read_fast():
    began = time.process_time()
    assert repo_detect.glob_hit("a?" * 9_900, "a" * 250) and not repo_detect.glob_hit("a?" * 9_900, "a" * 250 + "b")
    assert time.process_time() - began < 3


def test_config_with_many_collections_does_not_hold_the_server():
    names = ["d%d" % n for n in range(12_000)]
    config = "\n".join('base: "%s"' % name for name in names)
    began = time.process_time()
    found = repo_detect.candidate_dirs(["%s/a.md" % name for name in names], repo_detect.glob_bases(config))
    assert len(found) == len(names) and time.process_time() - began < 3


def test_too_many_filters_go_to_the_admin():
    """Не угадываем и не молчим: файл попадает в список неразобранных. Обычный большой файл разбираем."""
    texts = {"many.yml": "on:\n  push:\n    paths:\n" + "".join("      - 'site/part-%d/**'\n" % n for n in range(1500)),
             "flow.yml": "on:\n  push:\n    paths: [\n%s    ]\n" % ("      'content/**',\n" * 900),
             "long.yml": "on:\n  push:\n    branches: [main]\njobs:\n" + "  a:\n    runs-on: x\n" * 9000}
    unparsed = []
    assert push_workflows(texts, "main", "content/x.md", unparsed) == (["flow.yml", "long.yml"], ["flow.yml"])
    assert unparsed == ["many.yml"]


@pytest.mark.parametrize("workflow", [
    b"on:\n  push:\n    branches: ['**']\n    paths: [\n      'src/[a-z]*/**',\n      'astro.config.mjs'\n    ]\n",
    b"on:\n  push:\n    branches:\n      [main, 'echo/**']\n",
])
def test_multiline_filters_through_suggest(workflow):
    """Приемка 779, Б1: через полный suggest такая сборка видна, и запуск на нашей ветке тоже."""
    res = run(site({".github/workflows/deploy.yml": workflow}))
    assert "no_deploy_workflow" not in res.warnings and "workflow_filter_unparsed" not in res.warnings
    assert "deploy_on_any_branch" in res.warnings and res.evidence["deploy_workflows"] == ["deploy.yml"]


def test_unparsed_filter_warns_instead_of_500():
    res = run(site({".github/workflows/deploy.yml": b"on:\n  push:\n    branches: ['[z-a]']\n"}))
    assert "workflow_filter_unparsed" in res.warnings
    assert "no_deploy_workflow" not in res.warnings  # неразобранная работа может собирать сайт
    assert res.evidence["unparsed_workflows"] == ["deploy.yml"]


def test_paths_filters_use_article_path():
    ignore = {"w.yml": "on:\n  push:\n    paths-ignore: ['src/content/**']\n"}
    assert push_workflows(ignore, "main", "src/content/blog/echo-probe-slug.md") == ([], [])
    only = {"w.yml": "on:\n  push:\n    branches: [main]\n    paths: ['src/**']\n"}
    assert push_workflows(only, "main", "src/content/blog/echo-probe-slug.md") == (["w.yml"], [])
    assert push_workflows(only, "main", "data/blog/echo-probe-slug.md") == ([], [])


def test_deeply_nested_package_json_is_not_astro():
    assert repo_detect.is_astro("[" * 200_000) is False


def test_soft_404_does_not_confirm_url():
    class Any200(Live):
        def __call__(self, url, title="", fragment=""):
            self.calls.append(url)
            return live_page.OK
    live = Any200()
    s = run(site(), live)
    assert s.evidence["url_confirmed"] is False and "soft_404" in s.warnings
    assert any("echo-missing-page" in u for u in live.calls)


def test_mismatch_is_not_confirmation():
    class Mis(Live):
        def __call__(self, url, title="", fragment=""):
            return live_page.MISMATCH
    s = run(site(), Mis())
    assert s.evidence["url_confirmed"] is False and "url_unconfirmed" in s.warnings


def test_true_flags_not_static_and_values_never_copied():
    files = {"src/content/blog/%s.md" % n: article(n, extra="featured: true\nauthor: \"Ivan\"\ncategory: kitchens\n")
             for n in ("alpha", "beta", "gamma")}
    s = run(site(files))
    assert s.format["static"] == {"draft": False}  # одинаковые true и строки в постоянные поля не идут
    assert "true_flags" in s.warnings and {"featured", "author", "category"} <= set(s.evidence["unfilled_keys"])
    text = json.dumps(s.to_json())
    assert "Ivan" not in text and "kitchens" not in text


def test_workflows_skipped_warns():
    many = {".github/workflows/a%02d.yml" % i: b"on: workflow_dispatch\n" for i in range(11)}
    s = run(site(many))
    assert "workflows_skipped" in s.warnings and s.evidence["workflows_read"] == 10


def test_full_name_mismatch_is_repo_moved():
    gh = site()
    gh.full_name = "other/site"
    with pytest.raises(DetectError) as e:
        run(gh)
    assert e.value.code == "repo_moved"


def test_tree_unreadable():
    gh = site()
    gh.fail.append(("GET", r"/git/trees/", 404))
    with pytest.raises(DetectError) as e:
        run(gh)
    assert e.value.code == "contents_unreadable"


def test_big_file_not_read(monkeypatch):
    from echo_api.publishing import repo_detect
    monkeypatch.setattr(repo_detect, "MAX_TEXT", 20)  # package.json длиннее: не читается, Astro не найден
    assert "not_astro" in run(site()).warnings


def test_reads_are_bounded():
    gh = site({"src/content/blog/x%02d.md" % i: article("X%d" % i) for i in range(30)})
    run(gh)
    contents = [c for c in gh.calls if "/contents/" in c[1]]
    # package.json, 3 образца, 1 workflow; конфиг коллекций в этом репозитории нет
    assert len(contents) == 5 and all(m == "GET" for m, _ in gh.calls)


# ---------- админка: POST /api/admin/clients/{id}/repo-access/format/suggest ----------

@pytest.fixture
def detector():
    from echo_api import repo_suggest
    from echo_api.main import app
    box = {}

    def make():
        return repo_suggest.Detector(transport=box["gh"].transport(), live_check=box.get("live") or Live())
    app.dependency_overrides[repo_suggest.get_detector] = make
    yield box
    app.dependency_overrides.pop(repo_suggest.get_detector, None)


def _client(db, gh, confirm=False):
    from test_site_repo_publisher import setup_client
    cid, _ = setup_client(db, gh, confirm=confirm)
    return cid


def test_admin_suggest_returns_format_without_saving(admin, db, detector):  # noqa: F811
    from helpers import ORIGIN
    from sqlalchemy import select

    from echo_api import repo_access
    from echo_api.models import PlatformAuditLog
    gh = site({"src/content/blog/kak-vybrat.md": None})
    detector.update(gh=gh, live=Live({SITE + "/blog/gamma/"}))
    cid = _client(db, gh)
    before = len(gh.writes())
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers={"Origin": ORIGIN})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["format"]["dir"] == "src/content/blog" and body["repo"] == REPO and body["warnings"] == []
    assert TOKEN not in r.text and "Gamma" not in r.text
    assert r.headers["cache-control"] == "no-store"
    assert len(gh.writes()) == before  # ничего не записано в репозиторий
    db.expire_all()
    assert repo_access.state(db, cid) == "no_format"  # формат не сохранен: сохраняет админ через PUT
    audit = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "repo.format_suggest")).all()
    assert len(audit) == 1 and audit[0].detail == {"ok": True, "warnings": []}
    assert body["format"]["static"] == {"draft": False}
    # сразу второй запрос: предел обращений к GitHub на клиента
    again = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers={"Origin": ORIGIN})
    assert again.status_code == 429 and again.json() == {"error": "rate_limited"}
    ok = admin.put("/api/admin/clients/%s/repo-access/format" % cid, headers={"Origin": ORIGIN},
                   json={"format": body["format"]})
    assert ok.status_code == 200 and ok.json()["status"] == "active"


def test_admin_suggest_errors(admin, db, detector):  # noqa: F811
    from helpers import ORIGIN
    from sqlalchemy import text
    from test_publisher import make_client
    h = {"Origin": ORIGIN}
    gh = site()
    detector.update(gh=gh)
    assert admin.post("/api/admin/clients/not-a-uuid/repo-access/format/suggest", headers=h).status_code == 404
    bare = make_client(db, slug="bare", site=SITE)
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % bare, headers=h)
    assert r.status_code == 409 and r.json() == {"error": "no_access"}
    cid = _client(db, gh)
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'forbidden' WHERE client_id = :c"),
               {"c": cid})
    db.commit()
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 409 and r.json() == {"error": "needs_action"}
    db.execute(text("UPDATE repo_access SET status = 'active', reason = NULL, last_check_at = NULL "
                    "WHERE client_id = :c"), {"c": cid})
    db.commit()
    gh.fail.append(("GET", r"^/repos/%s$" % REPO, 401))
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 422 and r.json() == {"error": "token_invalid"}
    db.execute(text("UPDATE repo_access SET last_check_at = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    gh.fail[:] = [("GET", r"/git/trees/", 429)]
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 503 and r.json() == {"error": "github_rate_limited"}
    from sqlalchemy import select

    from echo_api.models import PlatformAuditLog
    errors = [a.detail.get("error") for a in db.scalars(select(PlatformAuditLog)
                                                         .where(PlatformAuditLog.action == "repo.format_suggest"))]
    assert sorted(errors) == ["github_rate_limited", "needs_action", "no_access", "token_invalid"]


def test_admin_suggest_held_client_and_no_site(admin, db, detector):  # noqa: F811
    from helpers import ORIGIN
    from sqlalchemy import text
    h = {"Origin": ORIGIN}
    gh = site()
    detector.update(gh=gh)
    cid = _client(db, gh)
    db.execute(text("UPDATE client SET status = 'closed' WHERE id = :c"), {"c": cid})
    db.commit()
    before = len(gh.calls)
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 409 and r.json() == {"error": "service_hold"}
    assert len(gh.calls) == before  # закрытого клиента не читаем
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :c"), {"c": cid})
    db.execute(text("UPDATE site SET url = '' WHERE client_id = :c"), {"c": cid})
    db.commit()
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 422 and r.json() == {"error": "no_site"}


def test_admin_confirm_refuses_changed_repo(admin, db, detector):  # noqa: F811
    from helpers import ORIGIN
    from sqlalchemy import text

    from echo_api import repo_access
    h = {"Origin": ORIGIN}
    gh = site()
    detector.update(gh=gh)
    cid = _client(db, gh)
    body = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h).json()
    db.execute(text("UPDATE repo_access SET repo = 'other-web/site' WHERE client_id = :c"), {"c": cid})
    db.commit()
    r = admin.put("/api/admin/clients/%s/repo-access/format" % cid, headers=h,
                  json={"format": body["format"], "repo": body["repo"]})
    assert r.status_code == 409 and r.json() == {"error": "repo_changed"}
    db.expire_all()
    assert repo_access.get(db, cid).format_confirmed_at is None


def test_admin_suggest_requires_current_consent(admin, db, detector):  # noqa: F811
    """Ж7 приемки PR 766: доступ, сохраненный с прежним текстом согласия, не читаем шире этого текста."""
    from helpers import ORIGIN
    from sqlalchemy import text

    from echo_api import repo_access
    h = {"Origin": ORIGIN}
    gh = site()
    detector.update(gh=gh)
    cid = _client(db, gh)
    assert repo_access.consent_version(db, cid) == repo_access.CONSENT_VERSION
    db.execute(text("UPDATE audit_log SET detail = jsonb_set(detail, '{consent_version}', '\"2026-12-16.3\"') "
                    "WHERE client_id = :c AND action = 'repo.connect'"), {"c": cid})
    db.commit()
    before = len(gh.calls)
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 409 and r.json() == {"error": "consent_outdated"}
    db.execute(text("DELETE FROM audit_log WHERE client_id = :c AND action = 'repo.connect'"), {"c": cid})
    db.commit()
    assert repo_access.consent_version(db, cid) is None
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 409 and r.json() == {"error": "consent_outdated"}  # версии нет: считаем устаревшей
    assert len(gh.calls) == before  # GitHub не читали
    # отказ до allow_call: предел обращений не потрачен, сразу после нового согласия запрос проходит
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers=h)
    assert r.status_code == 200, r.text  # согласие сохранено заново: читаем


def test_admin_suggest_releases_github_slot_before_live_check(admin, db, detector):  # noqa: F811
    """Н2 приемки PR 766: на время проверки живого сайта слот обращений к GitHub свободен."""
    from helpers import ORIGIN

    from echo_api import repo_access
    seen = []

    class SlotLive(Live):
        def __call__(self, url, title="", fragment=""):
            free = repo_access._SLOTS.acquire(blocking=False)  # noqa: SLF001
            if free:
                repo_access._SLOTS.release()  # noqa: SLF001
            seen.append(free)
            return super().__call__(url, title, fragment)

    gh = site()
    detector.update(gh=gh, live=SlotLive({SITE + "/blog/gamma/"}))
    cid = _client(db, gh)
    taken = 0
    while repo_access._SLOTS.acquire(blocking=False):  # noqa: SLF001 - занять все слоты, кроме одного
        taken += 1
    repo_access._SLOTS.release()  # noqa: SLF001
    taken -= 1
    try:
        r = admin.post("/api/admin/clients/%s/repo-access/format/suggest" % cid, headers={"Origin": ORIGIN})
        assert r.status_code == 200, r.text
        assert seen and all(seen)  # единственный свободный слот отпущен до проверки сайта
    finally:
        for _ in range(taken):
            repo_access._SLOTS.release()  # noqa: SLF001
    assert repo_access._SLOTS.acquire(blocking=False)  # noqa: SLF001 - слот не утек (отпущен ровно один раз)
    repo_access._SLOTS.release()  # noqa: SLF001


WORKFLOWS = [".github/workflows/w%d.yml" % i for i in range(5)]


@pytest.mark.parametrize("paths", [
    ["src/content/blog/a.md", "package.json", "astro.config.mjs", "src/pages/index.astro"],
    ["Gemfile", "_config.yml", "_posts/2020-01-01-a.md"],  # Jekyll (GitHub Pages)
    ["go.mod", "hugo.toml", "content/a.md"],  # Hugo с модулями
    ["composer.json", "index.html"],
    [".devcontainer/Dockerfile", "astro.config.mjs"],  # контейнер разработки
    ["src/content/blog/migrations/index.md", "src/content/docs/migrations/v2.md"],  # раздел статей
    ["docs/migrations/upgrade.py"],
    ["src/data/app.yaml"],  # файл данных сайта, не конфигурация App Engine
    ["app/page.tsx", "app/api/route.ts", "src/pages/api/form.ts"],  # Next.js и Astro: сам сайт
    ["src/app.ts"] + WORKFLOWS[:3],  # три работы CI не признак
    ["node_modules/x/server/index.js", "vendor/y/Dockerfile"],
    ["go.mod", "go.sum", "hugo.toml", "layouts/index.html"],  # Hugo с модулями, без main.go
    ["src/content/blog/app.py", "docs/main.go", "content/x/site.csproj"],  # примеры в статьях
    ["src/content/blog/migrations/knex.js", "src/lib/drizzle.ts"],  # статья и обычный файл сайта
])
def test_product_signs_static_sites_are_clean(paths):
    """Приемка PR 953, С1: обычный статический сайт не получает «код продукта»."""
    from echo_api.publishing.repo_detect import product_signs
    assert product_signs(paths) == []


@pytest.mark.parametrize("paths,signs", [
    (["Dockerfile", "web/index.html"], ["docker"]),
    (["Containerfile"], ["docker"]),
    (["dockerfile"], ["docker"]),
    (["deploy/docker-compose.prod.yml"], ["docker"]),
    (["compose.yaml"], ["docker"]),
    (["app/migrations/versions/0001_init.py"], ["migrations", "server_code"]),
    (["alembic/versions/1.py"], ["migrations"]),
    (["db/migrate/20200101_create.rb"], ["migrations"]),
    (["prisma/migrations/1/migration.sql"], ["migrations"]),
    (["server/index.js"], ["server_code"]),  # С2: серверный JS и TS
    (["server/routes/users.ts"], ["server_code"]),
    (["backend/src/main.ts"], ["server_code"]),  # NestJS
    (["apps/api/src/main.ts"], ["server_code"]),  # монорепозиторий
    (["product/backend/main.go"], ["server_code"]),  # на любой глубине
    (["cmd/tool/main.go"], ["server_code"]),
    (["manage.py"], ["server_code"]),
    (["pom.xml"], ["server_code"]),
    (["build.gradle"], ["server_code"]),
    (["mix.exs"], ["server_code"]),
    (["src/main.rs"], ["server_code"]),
    (["infra/main.tf"], ["infra"]),
    (["charts/app/Chart.yaml"], ["infra"]),
    (["k8s/deploy.yaml"], ["infra"]),
    (["ops/systemd/echo-api.service"], ["infra"]),
    (["Procfile"], ["infra"]),
    (["fly.toml"], ["infra"]),
    (["app.yaml"], ["infra"]),
    (["main.go", "go.mod"], ["server_code"]),  # хвосты приемки PR 953: Go в корне
    (["app.py", "templates/index.html"], ["server_code"]),  # Flask
    (["wsgi.py"], ["server_code"]),
    (["Api/Api.csproj", "Api/Program.cs"], ["server_code"]),  # .NET
    (["Site.fsproj"], ["server_code"]),
    (["migrations/20240101_users.js"], ["migrations"]),  # knex
    (["db/migrations/20240101-create-user.cjs"], ["migrations"]),  # sequelize
    (["src/migration/1700000000-Init.ts"], ["migrations"]),  # typeorm
    (["src/migrations/1700000000-Init.ts"], ["migrations"]),
    (["drizzle/0000_init.sql", "drizzle/meta/_journal.json"], ["migrations"]),  # drizzle-kit
    (WORKFLOWS, ["many_workflows"]),
    (["app/echo_api/main.py", "app/migrations/versions/0001_init.py", "ops/systemd/echo-api.service",
      "site/build.mjs"] + WORKFLOWS, ["migrations", "server_code", "infra", "many_workflows"]),
])
def test_product_signs_by_paths_only(paths, signs):
    """Часть 4 решения 895: код продукта рядом с сайтом виден по путям дерева, файлы не читаются."""
    from echo_api.publishing.repo_detect import product_signs
    assert product_signs(paths) == signs


@pytest.mark.parametrize("files,signs", [
    ({"alembic/versions/1.py": b"x = 1\n"}, ["migrations"]),
    ({"infra/main.tf": b"terraform {}\n"}, ["infra"]),
])
def test_any_strong_sign_alone_warns(files, signs):
    """Каждый сильный признак сам дает product_code (не только docker)."""
    s = run(site(files))
    assert s.evidence["product_signs"] == signs and "product_code" in s.warnings


def test_weak_sign_alone_does_not_warn():
    """Слабый признак (больше трех работ CI) записан, но предупреждения не дает."""
    s = run(site({".github/workflows/w%d.yml" % i: b"on: workflow_dispatch\n" for i in range(4)}))
    assert s.evidence["product_signs"] == ["many_workflows"] and "product_code" not in s.warnings


def test_product_code_warning_in_suggestion():
    gh = site({"Dockerfile": b"FROM python:3.13\n", "server/api/main.py": b"print(1)\n"})
    s = run(gh)
    assert "product_code" in s.warnings and s.evidence["product_signs"] == ["docker", "server_code"]
    assert s.format is not None  # формат предлагается: решает клиент, мы только предупреждаем
    plain = run(site())
    assert "product_code" not in plain.warnings and plain.evidence["product_signs"] == []


# ---------- договор .echo-ai.json (часть 4 решения 895, SITE-REPO-ISOLATION, раздел 6) ----------

CONTRACT = {"generator": "custom", "dir": "blog", "file": "{slug}.md", "url": SITE + "/blog/{slug}/",
            "fields": {"title": "title", "description": "description", "date": "date", "updated": "updated",
                       "slug": "slug"},
            "static": {"status": "published"}, "body": "markdown"}


def blog_post(slug="alpha", title="Alpha"):
    return ("---\ntitle: \"%s\"\ndescription: \"Opisanie\"\ndate: 2026-11-01\nupdated: 2026-11-02\nslug: %s\n"
            "status: published\n---\n\nText\n" % (title, slug)).encode()


def contract_site(contract=CONTRACT, files=None):
    gh = FakeGitHub()
    base = {".echo-ai.json": json.dumps(contract).encode() if isinstance(contract, dict) else contract,
            "blog/.gitkeep": b"", "README.md": b"# blog\n"}
    base.update(files or {})
    for path, data in base.items():
        if data is not None:
            gh.foreign_file(path, data)
    return gh


def test_contract_gives_format_without_articles():
    """Репозиторий статей без статей (echo-ai-blog): формат из договора, адрес проверить нечем, сборки в нем нет."""
    gh = contract_site()
    s = run(gh, Live())
    assert s.format == RepoFormat.parse(CONTRACT, SITE).to_json()
    assert s.evidence["source"] == "contract" and s.evidence["generator"] == "custom" and s.evidence["samples"] == 0
    assert "url_unconfirmed" in s.warnings and "no_deploy_workflow" in s.warnings
    assert "contract_dir_missing" not in s.warnings and "contract_fields_mismatch" not in s.warnings
    assert gh.writes() == []


def test_contract_wrapped_form_from_handoff():
    """Форма из задания агенту и ТЗ (docs/CONNECT-HANDOFF.md, раздел 4): {"echo_ai": 1, "format": {...}}."""
    s = run(contract_site({"echo_ai": 1, "format": CONTRACT}), Live())
    assert s.format == RepoFormat.parse(CONTRACT, SITE).to_json() and "contract_invalid" not in s.warnings
    # файл переадресаций назван рядом с форматом: его читает объединение страниц, на формат он не влияет
    s = run(contract_site({"echo_ai": 1, "format": CONTRACT, "redirects": {"file": "r.json", "kind": "json"}}), Live())
    assert s.format == RepoFormat.parse(CONTRACT, SITE).to_json() and "contract_invalid" not in s.warnings
    for bad in ({"echo_ai": 2, "format": CONTRACT}, {"echo_ai": 1, "format": CONTRACT, "x": 1},
                {"echo_ai": 1, "format": "x"}, {"echo_ai": True, "format": CONTRACT},
                {"echo_ai": 1.0, "format": CONTRACT}, {"echo_ai": "1", "format": CONTRACT}):
        s = run(contract_site(bad), Live())
        assert s.format is None and "contract_invalid" in s.warnings, bad


def test_contract_wins_over_astro_and_confirms_url_by_existing_article():
    gh = contract_site(files={"package.json": PKG, ".github/workflows/deploy.yml": DEPLOY,
                              "src/content/blog/x.md": article("X"), "blog/alpha.md": blog_post("alpha"),
                              "blog/beta.md": blog_post("beta-post")})
    s = run(gh, Live({SITE + "/blog/beta-post/"}))
    assert s.evidence["source"] == "contract" and s.format["dir"] == "blog" and s.format["generator"] == "custom"
    assert s.evidence["url_confirmed"] is True and s.warnings == []
    assert s.evidence["deploy_workflows"] == ["deploy.yml"] and s.evidence["files"] == {"md": 2}


def test_contract_deploy_filter_checked_against_contract_dir():
    """Сборка по push с фильтром paths мимо каталога статей договора: статья после слияния сайт не пересоберет
    (приемка «сломай» PR 1018, С2, M22)."""
    files = {".github/workflows/deploy.yml": b"on:\n  push:\n    branches: [main]\n    paths: ['src/**']\n",
             "blog/alpha.md": blog_post("alpha")}
    s = run(contract_site(files=files), Live({SITE + "/blog/alpha/"}))
    assert "no_deploy_workflow" in s.warnings and s.evidence["deploy_workflows"] == []
    files[".github/workflows/deploy.yml"] = b"on:\n  push:\n    branches: [main]\n    paths: ['blog/**']\n"
    s = run(contract_site(files=files), Live({SITE + "/blog/alpha/"}))
    assert "no_deploy_workflow" not in s.warnings and s.evidence["deploy_workflows"] == ["deploy.yml"]


ASTRO_HTML = {"generator": "astro", "dir": "blog", "file": "{slug}.md", "url": SITE + "/blog/{slug}/",
              "fields": {"title": "title", "description": "description", "date": "date"}, "body": "html"}


def test_contract_html_body_without_astro_goes_to_team():
    """Договор astro с телом html на сайте не на Astro (Jekyll, Hugo): шаблонизатор обработает {{ }} в статье, поэтому
    без проверки пробным файлом решает команда (CONNECT-HANDOFF, решения 847 (2), 809 (5); «сломай» PR 1018, С1)."""
    post = b"---\ntitle: A\ndescription: D\ndate: 2026-11-01\n---\n\n<p>{{ site.title }}</p>\n"
    files = {"_config.yml": b"title: x\n", "Gemfile": b"gem 'jekyll'\n", ".github/workflows/deploy.yml": DEPLOY,
             "blog/alpha.md": post}
    s = run(contract_site(ASTRO_HTML, files=files), Live({SITE + "/blog/alpha/"}))
    assert s.format is not None and "contract_html_unverified" in s.warnings
    assert s.format["body"] == "html"
    files["package.json"] = PKG  # сайт на Astro: предлагаем markdown, остальное как в договоре
    s = run(contract_site(ASTRO_HTML, files=files), Live({SITE + "/blog/alpha/"}))
    assert s.warnings == []
    assert s.format == {**RepoFormat.parse(ASTRO_HTML, SITE).to_json(), "body": "markdown"}


def test_contract_offer_fields_missing_in_ordinary_articles_are_fine():
    """Поля отрасли и услуги есть только у таких страниц: их отсутствие в шапках статей договору не противоречит."""
    contract = {**CONTRACT, "fields": {**CONTRACT["fields"], "segment": "industry", "service": "service"}}
    s = run(contract_site(contract, files={"blog/alpha.md": blog_post()}), Live({SITE + "/blog/alpha/"}))
    assert "contract_fields_mismatch" not in s.warnings and s.format["fields"]["segment"] == "industry"
    assert s.format["fields"]["service"] == "service"


def test_contract_fields_not_in_articles_warns():
    gh = contract_site(files={"blog/alpha.md": article("Alpha")})  # шапка Astro: pubDate, draft, нет slug и status
    s = run(gh, Live({SITE + "/blog/alpha/"}))
    assert "contract_fields_mismatch" in s.warnings and s.format is not None
    assert s.evidence["missing_keys"] == ["date", "slug", "status", "updated"]


def test_contract_dir_missing_warns():
    gh = contract_site(dict(CONTRACT, dir="posts"))
    s = run(gh, Live())
    assert "contract_dir_missing" in s.warnings and s.format["dir"] == "posts"


@pytest.mark.parametrize("contract,code", [
    (b"{not json", "format_json"),
    (b'{"dir": "blog", "dir": "posts"}', "format_json"),  # повтор ключа
    (b"[1, 2]", "format_json"),
    (dict(CONTRACT, url="https://evil.example/blog/{slug}/"), "format_url"),  # чужой сайт
    (dict(CONTRACT, dir=".github/workflows"), "format_dir"),
    (dict(CONTRACT, dir="../x"), "format_dir"),
    (dict(CONTRACT, body="html"), "format_body"),  # свой сборщик только с markdown
    (dict(CONTRACT, extra="x"), "format_keys"),
])
def test_bad_contract_gives_no_format_and_no_fallback(contract, code):
    """Испорченный договор: формата нет, распознавание Astro молча не подставляется."""
    gh = contract_site(contract, files={"package.json": PKG, "src/content/blog/alpha.md": article("Alpha")})
    s = run(gh, Live({SITE + "/blog/alpha/"}))
    assert s.format is None and "contract_invalid" in s.warnings and s.evidence["contract_error"] == code
    assert s.evidence["source"] == "contract" and gh.writes() == []


def test_detect_source_marked():
    assert run(site()).evidence["source"] == "detect"


def _put(who, cid, **body):
    from helpers import ORIGIN
    return who.put("/api/admin/clients/%s/repo-access/format" % cid, headers={"Origin": ORIGIN}, json=body)


def test_new_html_body_needs_a_trial_file(admin, db, detector):  # noqa: F811
    """Issue 896: тело html сайт может показать текстом с тегами; без пробного файла формат с ним не сохраняется."""
    from sqlalchemy import select

    from echo_api import repo_access
    from echo_api.models import AuditLog
    gh = site()
    detector.update(gh=gh)
    cid = _client(db, gh)
    good = run(site()).format
    html = {**good, "body": "html"}
    silent = {k: v for k, v in good.items() if k != "body"}  # без поля тело тоже html
    for fmt in (html, silent):
        r = _put(admin, cid, format=fmt)
        assert r.status_code == 422 and r.json() == {"error": "format", "code": "html_unchecked"}
    assert _put(admin, cid, format=html, html_checked="yes").status_code == 422  # отметка только true или false
    db.expire_all()
    assert repo_access.state(db, cid) == "no_format" and repo_access.get(db, cid).format is None
    ok = _put(admin, cid, format=html, html_checked=True)
    assert ok.status_code == 200 and ok.json()["status"] == "active" and ok.json()["format"]["body"] == "html"
    # уже подтвержденное тело html правится без новой отметки, а после перехода на markdown назад снова с отметкой
    assert _put(admin, cid, format={**html, "static": {"draft": True}}).status_code == 200
    assert _put(admin, cid, format=good, html_checked=True).status_code == 200
    assert _put(admin, cid, format=html).json()["code"] == "html_unchecked"
    log = select(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == "repo.format")
    marks = [a.detail["html_checked"] for a in db.scalars(log.order_by(AuditLog.created_at))]
    assert marks == [True, False, False]
