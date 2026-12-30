"""Канал «репозиторий сайта» без базы (решение 131, docs/SITE-REPO.md): формат Astro, адаптер на поддельном GitHub,
живая проверка страницы. Требования раздела 13 и Issue #589 закреплены тестами здесь и в test_site_repo_publisher.py."""
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fake_github import REPO, TOKEN, FakeGitHub

from echo_api.publishing import live_page
from echo_api.publishing.base import AMBIGUOUS, FOUND, NOT_FOUND, NotSent, Outgoing, Rejected, Unknown
from echo_api.publishing.github_repo import (
    PR_CLOSED,
    PR_MERGED,
    PR_OPEN,
    AccessProblem,
    GitHubClient,
    RepoChannel,
    blob_sha,
    branch_for,
    check_access,
    mark_for,
    repo_target,
    token_expiration,
    valid_repo,
)
from echo_api.publishing.repo_format import FormatError, RepoFormat, inert_body

SECRET = b"s" * 32
SITE = "https://acme.example"
RAW = {"generator": "astro", "dir": "src/content/blog", "file": "{slug}.md", "url": SITE + "/blog/{slug}/",
       "fields": {"title": "title", "description": "description", "date": "pubDate"}}
PATH = "src/content/blog/kak-vybrat.md"
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def fmt(**kw):
    return RepoFormat.parse({**RAW, **kw}, SITE)


def item(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", body="<p>Первый абзац статьи про кухни "
         "и размеры, длиннее сорока знаков.</p>\n\n<p>Второй</p>", key="echo-k1", repo_round=0, markdown=""):
    return Outgoing(key=key, channel="site", slug=slug, title=title, body=body, published_on="2026-12-10",
                    description="Описание", repo_round=repo_round, markdown=markdown)


class Live:
    """Поддельная проверка адреса: результат по url, вызовы записываются."""

    def __init__(self, result=live_page.NOT_FOUND):
        self.result, self.urls = result, []

    def __call__(self, url):
        self.urls.append(url)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def channel(gh, live=None, secret=SECRET, problems=None, **kw):
    client = GitHubClient(TOKEN, REPO, transport=gh.transport())
    on = (lambda reason: problems.append(reason)) if problems is not None else None
    return RepoChannel(client, fmt(**kw), marker_secret=secret, live_check=live or Live(), on_access_problem=on)


# ---------- формат ----------

@pytest.mark.parametrize("change,code", [
    ({"generator": "hugo"}, "format_generator"),
    ({"dir": "../etc"}, "format_dir"),
    ({"dir": ".github/workflows"}, "format_dir"),
    ({"file": "{slug}.mdx"}, "format_file"),
    ({"url": "https://other.example/blog/{slug}/"}, "format_url"),
    ({"url": SITE + "/blog/x{slug}/"}, "format_url"),
    ({"url": "http://acme.example/blog/{slug}/"}, "format_url"),
    ({"url": SITE + "/blog/{slug}/?a=1"}, "format_url"),
    ({"fields": {"description": "d"}}, "format_fields"),
    ({"fields": {"title": "t", "date": "t"}}, "format_fields"),
    ({"extra": 1}, "format_keys"),
    ({"body": "mdx"}, "format_body"),
    # свой сборщик может экранировать сырой HTML: только markdown (решение 895)
    ({"generator": "custom"}, "format_body"),
    ({"generator": "custom", "body": "html"}, "format_body"),
])
def test_format_is_strict(change, code):
    with pytest.raises(FormatError) as e:
        fmt(**change)
    assert e.value.code == code


def test_format_roundtrip_and_read_back():
    f = fmt()
    data = f.render(slug="kak-vybrat", title='Он сказал "да" \\ ok', description="", when=NOW,
                    html="<p>Абзац</p>\n\n\n<p>Два</p>")
    text = data.decode()
    assert text.startswith('---\ntitle: "Он сказал \\"да\\" \\\\ ok"\npubDate: "2026-12-10"\n---\n')
    assert "description" not in text  # пустое описание не пишется
    assert "\n\n<p>" in text and "<p>Абзац</p>\n<p>Два</p>" in text  # тело без пустых строк (HTML-блок не рвется)
    assert f.read_back(data) == ('Он сказал "да" \\ ok', "\n<p>Абзац</p>\n<p>Два</p>\n")
    assert f.path("kak-vybrat") == PATH and f.page_url("kak-vybrat") == SITE + "/blog/kak-vybrat/"
    assert f.read_back(b"---\ntitle: 'It''s new' \n---\n<p>x</p>\n")[0] == "It's new"
    assert f.read_back(b"---\ntitle: plain text # note\n---\n")[0] == "plain text"
    assert f.read_back(b"---\ntitle: |\n  multi\n---\n")[0] == ""


def test_segment_goes_to_its_field_only_for_industry_pages():
    """Поле отрасли пишется, если формат его назвал и статья это страница под отрасль."""
    gh = FakeGitHub()
    fields = {**RAW["fields"], "segment": "industry"}
    f = fmt(fields=fields)
    assert RepoFormat.parse(f.to_json(), SITE) == f
    page = dict(slug="s", title="Т", description="О", when=NOW, html="<p>x</p>")
    assert b'\nindustry: "\xd0\x9b\xd0\xbe\xd0\xb3"\n' in f.render(**page, segment="Лог")
    assert b"industry" not in f.render(**page) and b"industry" not in fmt().render(**page, segment="Лог")
    for bad in ("Ло\x07г", "Ло\u2028г"):
        with pytest.raises(FormatError, match="bad_text"):
            f.render(**page, segment=bad)
    with pytest.raises(FormatError, match="template_syntax"):
        fmt(fields=fields, body="markdown").render(**page, markdown=MD, segment="{{ x }}")
    channel(gh, fields=fields).publish(replace(item(), segment="Логистика"))
    sent = [data for br in gh.branches.values() for data in br["files"].values()]
    assert len(sent) == 1 and 'industry: "Логистика"' in sent[0].decode()


def test_service_page_is_marked_only_when_the_format_names_the_field():
    gh = FakeGitHub()
    fields = {**RAW["fields"], "service": "service"}
    f = fmt(fields=fields)
    assert RepoFormat.parse(f.to_json(), SITE) == f
    page = dict(slug="s", title="Т", description="О", when=NOW, html="<p>x</p>")
    assert b"\nservice: true\n" in f.render(**page, service=True)
    assert b"service" not in f.render(**page) and b"service" not in fmt().render(**page, service=True)
    channel(gh, fields=fields).publish(replace(item(), service=True))
    sent = [data for br in gh.branches.values() for data in br["files"].values()]
    assert len(sent) == 1 and "\nservice: true\n" in sent[0].decode()


MD = ("Первый абзац статьи про кухни и размеры, длиннее сорока знаков.\r\n\r\n## Таблица\r\n\r\n"
      "| a | b |\n|---|---|\n| 1 | 2 |\n")
CUSTOM = {"generator": "custom", "body": "markdown", "dir": "blog",
          "fields": {"title": "title", "description": "description", "date": "date"}, "static": {"status": "published"}}


def md_item(markdown=MD, **kw):
    return item(markdown=markdown, **kw)


def test_markdown_body_written_as_in_content_file():
    """Решение 895, часть 2: тело markdown пишется как в файле контента (переводы строк к LF), HTML тела не нужен."""
    f = fmt(**CUSTOM)
    data = f.render(slug="kak-vybrat", title="Заголовок", description="Описание", when=NOW, html="<p>не он</p>",
                    markdown=MD)
    text = data.decode()
    assert text == ('---\ntitle: "Заголовок"\ndescription: "Описание"\ndate: "2026-12-10"\nstatus: "published"\n---\n\n'
                    "Первый абзац статьи про кухни и размеры, длиннее сорока знаков.\n\n## Таблица\n\n"
                    "| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert "\r" not in text and "не он" not in text
    title, body = f.read_back(data)
    assert title == "Заголовок"
    html = f.body_html(body)  # тот же разборщик, что у статей: таблица и заголовок, сырого HTML нет
    assert '<h2 id="tablica">Таблица</h2>' in html and "<table>" in html
    frag = live_page.fragment_of(html)
    assert frag and frag in live_page.norm_text("Первый абзац статьи про кухни и размеры, длиннее сорока знаков.")
    assert fmt(generator="astro", body="markdown").body == "markdown"  # Astro .md тоже может взять markdown


@pytest.mark.parametrize("bad,code", [("", "no_markdown"), ("\n \n", "no_markdown"), ("a\x00b", "bad_text"),
                                      ("a\u2028b", "bad_text"), ("<div>скрытое</div>", "raw_html"),
                                      ("Текст <span hidden>x</span>", "raw_html"), ("<!-- note -->", "raw_html"),
                                      ("Текст {{ site.secret }}", "template_syntax"),
                                      ("```\n{% include x %}\n```", "template_syntax"), ("a {# b", "template_syntax"),
                                      # обходы через экранирование markdown и сущности (приемка «сломай» 919, С2)
                                      ("Текст \\{\\{ site.secret \\}\\}", "template_syntax"),
                                      ("Текст {&#123; site.secret }}", "template_syntax"),
                                      ("Текст &#123;&#123; x }}", "template_syntax"),
                                      ("Текст &lbrace;% x %}", "template_syntax"),
                                      # адрес, который mdrender делает текстом, а сборщик ссылкой (приемка 919, С3)
                                      ("Купите [скидка](javascript:alert(document.cookie))", "unsafe_link"),
                                      ("См. [другую статью](drugaya-statya)", "unsafe_link"),
                                      ("![схема](data:image/png;base64,AAAA)", "unsafe_link"),
                                      ("Текст [x][r]\n\n[r]: vbscript:msgbox", "unsafe_link"),
                                      ("Текст <javascript:alert(1)>", "unsafe_link"),
                                      ("Текст [x](//evil.example/a)", "unsafe_link"),
                                      # вставки кода и списки атрибутов (Issue 925, приемка «сломай» PR 924)
                                      ("Текст <%= process.env.X %>", "template_syntax"),
                                      ("```\n<% echo %>\n```", "template_syntax"),
                                      ("Цена ${price}", "template_syntax"), ("Текст &#36;{x}", "template_syntax"),
                                      ("Абзац текста.\n{: onclick=\"alert(1)\" }", "attr_list"),
                                      ("## Раздел {: onmouseover=\"alert(1)\" }", "attr_list"),
                                      ("[ссылка](https://example.com/){: onclick=\"alert(1)\" }", "attr_list"),
                                      ("Текст *выделение*{.c}", "attr_list"), ("Абзац\n\n{: .c}", "attr_list"),
                                      ("Текст {onclick=x}", "attr_list"), ("Текст \\{: .c }", "attr_list"),
                                      ("| a |\n| --- |\n| b {: .c } |", "attr_list"),
                                      ("Текст { *a* }", "attr_list"),
                                      # обходы приемки 933: вложенные скобки, отступ в списке, перенос внутри группы
                                      ("Абзац текста.\n{: onclick=\"alert(1)\" data-x=\"{}\" }", "attr_list"),
                                      ("*выделение*{: onclick=\"f({})\"}", "attr_list"),
                                      ("## Заголовок {: onclick=\"f({})\"}", "attr_list"),
                                      ("1. пункт\n\n       текст\n       {: onclick=\"alert(1)\"}", "attr_list"),
                                      ("*выделение*{:\nonclick=\"alert(1)\"}", "attr_list"),
                                      ("Абзац текста.\n{: onclick=\"alert(1)\"\n}", "attr_list"),
                                      ("[текст]{\nonclick=\"alert(1)\"}", "attr_list"),
                                      ("# Заголовок {\n#evil}", "attr_list"),
                                      ("> цитата\n>\n>         {: onclick=\"x\"}", "attr_list"),
                                      # код у markdown-it, но не у сборщика (дельта приемки 933): сведения ограждения,
                                      # незакрытое ограждение, строка с отступом под сноской
                                      ("~~~ {.c onclick=\"alert(1)\"}\nкод\n~~~", "attr_list"),
                                      ("```python {onclick=\"alert(1)\"}\nx = 1\n```", "attr_list"),
                                      ("``` {: onclick=\"alert(1)\"}\nкод\n```", "attr_list"),
                                      ("~~~\nтекст\n{: onclick=\"alert(1)\"}", "attr_list"),
                                      ("```\nтекст\n{: onclick=\"alert(1)\"}", "attr_list"),
                                      ("- пункт\n\n  ~~~\n  текст\n  {: onclick=\"alert(1)\"}\n\nабзац", "attr_list"),
                                      ("Текст[^1].\n\n[^1]: /snoska\n    {: onclick=\"alert(1)\"}", "attr_list"),
                                      ("Текст\n\n    {: onclick=\"alert(1)\"}", "attr_list"),
                                      # ограждения, которые markdown-it закрывает, а сборщик нет (вторая дельта 933);
                                      # с тех пор {...} запрещено и в коде, как {{ (решение 809 (5), уточнение)
                                      ("- пункт\n\n  ~~~\n  текст\n  {: onclick=\"a\"}\n\n  ~~~", "attr_list"),
                                      ("> ~~~\n> текст\n> {: onclick=\"a\"}\n>\n> ~~~", "attr_list"),
                                      ("~~~\n*a*{: onclick=\"a\"}\n   ~~~", "attr_list"),
                                      ("~~~\n*a*{: onclick=\"a\"}\n    ~~~", "attr_list"),
                                      ("```\n*a*{: onclick=\"a\"}\n````", "attr_list"),
                                      ("```\nтекст\n\n*a*{: onclick=\"a\"}\n```", "attr_list"),
                                      ("Текст\n~~~\n*a*{: onclick=\"a\"}\n~~~", "attr_list"),
                                      ("Код `{: .c }` в строке", "attr_list"), ("```\n{\"a\": 1}\n```", "attr_list"),
                                      ("```python\nd = {1: 2}\n```", "attr_list"), ("Текст &#123;: .c }", "attr_list")])
def test_markdown_body_rejected(bad, code):
    with pytest.raises(FormatError) as e:
        fmt(**CUSTOM).render(slug="s", title="t", description="", when=NOW, html="<p>x</p>", markdown=bad)
    assert e.value.code == code


@pytest.mark.parametrize("ok", ["Скобки {} и { } пустые", "Пусто {:} и { : }", "Код `{}` в строке",
                                "Процент 5% и знак < 3", "```\nprint(1)\n```"])
def test_markdown_body_allows_inert_braces(ok):
    # пустые скобки инертны у любого сборщика: такие статьи не отклоняются
    fmt(**CUSTOM).render(slug="s", title="t", description="", when=NOW, html="<p>x</p>", markdown=ok)


def test_attr_list_check_is_linear():
    # тело в 800 КБ с { без закрывающей: прежнее регулярное выражение шло минутами (приемка «сломай» PR 933, Б4)
    import time

    from echo_api.publishing import repo_format
    body = "Текст { " * 100_000
    started = time.monotonic()
    assert repo_format._attr_list(body) is False
    assert repo_format._attr_list(body + "}") is True
    # длинная полоса пробелов после { (откат \s*:?\s* был квадратичным, вторая дельта Б4)
    spaces = "{" + " " * 200_000 + "x"
    assert repo_format._attr_list(spaces) is False
    assert repo_format._attr_list(spaces + "}") is True
    assert repo_format._attr_list("{" + " " * 200_000 + "}") is False
    assert time.monotonic() - started < 1.0




@pytest.mark.parametrize("field", ["title", "description"])
def test_markdown_format_rejects_template_syntax_in_header(field):
    """Решение 809 (5): заголовок тоже проходит через шаблонизатор сборщика."""
    kw = {"title": "t", "description": "", field: "Цена {{ price }}"}
    with pytest.raises(FormatError) as e:
        fmt(**CUSTOM).render(slug="s", when=NOW, html="", markdown="Текст", **{**kw, field: "Цена {&#123; price }}"})
    assert e.value.code == "template_syntax"
    with pytest.raises(FormatError) as e:
        fmt(**CUSTOM).render(slug="s", when=NOW, html="", markdown="Текст", **kw)
    assert e.value.code == "template_syntax"
    assert fmt().render(slug="s", when=NOW, html="<p>x</p>", **kw)  # Astro .md с HTML: скобки инертны (Б1)


def test_markdown_without_raw_html_passes():
    """Автоссылка, код и знаки сравнения не сырой HTML."""
    ok = ("Адрес <https://acme.example/a> и `<div>` в коде.\n\n```\n<p>пример</p>\n```\n\n2 < 3 и 5 > 4\n\n"
          "[раздел](/blog/a/), [якорь](#tablica), [почта](mailto:a@acme.example), www.acme.example и "
          "`[x](javascript:1)` в коде")
    assert fmt(**CUSTOM).render(slug="s", title="t", description="", when=NOW, html="", markdown=ok)


def test_markdown_raw_html_stays_text_on_read_back():
    """Сырой HTML в markdown не исполняется ни в сверке, ни на echo-ai.tech (site/lib/blog.mjs экранирует так же)."""
    html = fmt(**CUSTOM).body_html("<script>alert(1)</script>\n\nАбзац")
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_publish_markdown_mismatch_is_rejected_before_any_write():
    """Публикатор пометил markdown несверенным (изменен мимо импорта): формат markdown отказывает, astro с html идет."""
    gh = FakeGitHub()
    bad = Outgoing(key="echo-k1", channel="site", slug="kak-vybrat", title="Заголовок статьи", body="<p>x</p>",
                   published_on="2026-12-10", markdown="", markdown_mismatch=True)
    with pytest.raises(Rejected, match="markdown_hash_mismatch"):
        channel(gh, **CUSTOM).publish(bad)
    assert gh.writes() == []
    assert channel(gh).publish(bad).remote_status == "awaiting"  # формат с телом html markdown не берет


def test_publish_markdown_format_writes_markdown_and_empty_is_rejected():
    gh = FakeGitHub()
    ch = channel(gh, **CUSTOM)
    res = ch.publish(md_item())
    data = gh.branches["echo/kak-vybrat"]["files"]["blog/kak-vybrat.md"]
    assert res.revision == blob_sha(data) and "## Таблица" in data.decode() and "<p>" not in data.decode()
    gh.merge(1)
    fr = ch.follow(md_item(), "1")
    assert fr.state == PR_MERGED and fr.files_ok and fr.base_title == "Как выбрать кухню: таблица размеров"
    assert fr.base_fragment and fr.base_fragment in live_page.norm_text(MD)
    writes = len(gh.writes())
    with pytest.raises(Rejected, match="no_markdown"):
        channel(gh, **CUSTOM).publish(md_item(markdown="", slug="pusto"))
    assert len(gh.writes()) == writes  # отказ до любого запроса на запись


def test_inert_body_keeps_pre_text():
    assert inert_body("<p>a</p>\n\n<p>b</p>\n<pre>x\n\ny</pre>") == "<p>a</p>\n<p>b</p>\n<pre>x&#10;\ny</pre>"


@pytest.mark.parametrize("bad", ["a\x00b", "a\x85b", "a b", "﻿a"])
def test_control_chars_rejected(bad):
    with pytest.raises(FormatError):
        fmt().render(slug="s", title=bad, description="", when=NOW, html="<p>x</p>")


def test_too_big_rejected():
    with pytest.raises(FormatError):
        fmt().render(slug="s", title="t", description="", when=NOW, html="<p>%s</p>" % ("x" * (1024 * 1024)))


def test_repo_names_and_target():
    assert valid_repo("acme-web/site") and not valid_repo("acme/..") and not valid_repo("acme/x.git")
    assert not valid_repo("a/b/c") and not valid_repo("acme")
    assert repo_target("Acme-Web/Site", "src/content/blog") == "repo:github:acme-web/site/src/content/blog"
    assert branch_for("s", 0) == "echo/s" and branch_for("s", 2) == "echo/s-r2"
    assert mark_for(SECRET, "k", 0) != mark_for(SECRET, "k", 1) != mark_for(b"t" * 32, "k", 1)
    assert len(mark_for(SECRET, "k", 0)) == 32


def test_token_never_in_repr():
    gh = FakeGitHub()
    client = GitHubClient(TOKEN, REPO, transport=gh.transport())
    assert TOKEN not in repr(client) and TOKEN not in repr(channel(gh))
    with pytest.raises(ValueError):
        GitHubClient("ghp_classic", REPO)


def test_token_expiration_header():
    assert token_expiration({"github-authentication-token-expiration": "2027-12-16 10:00:00 +0300"}) == \
        datetime(2027, 12, 16, 7, 0, tzinfo=UTC)
    assert token_expiration({}) is None


def test_check_access_reads_only():
    gh = FakeGitHub()
    report = check_access(GitHubClient(TOKEN, REPO, transport=gh.transport()), "src/content/blog")
    assert report.problem is None and report.base_branch == "main"
    assert gh.writes() == []
    gh.archived = True
    assert check_access(GitHubClient(TOKEN, REPO, transport=gh.transport()), "").problem == "archived"
    gh.fail.append(("GET", r"/repos/acme-web/site$", 401))
    assert check_access(GitHubClient(TOKEN, REPO, transport=gh.transport()), "").problem == "token_invalid"


# ---------- публикация ----------

def test_publish_opens_one_pr_with_mark_and_retry_finds_it():
    gh, live = FakeGitHub(), Live()
    ch = channel(gh, live)
    res = ch.publish(item())
    assert res.remote_status == "awaiting" and res.external_id == "1" and res.url == SITE + "/blog/kak-vybrat/"
    pr = gh.prs[1]
    assert pr["head"] == "echo/kak-vybrat" and pr["base"] == "main"
    data = gh.branches["echo/kak-vybrat"]["files"][PATH]
    assert res.revision == blob_sha(data)
    mark = mark_for(SECRET, "echo-k1", 0)
    assert "Echo-Mark: " + mark in gh.branches["echo/kak-vybrat"]["commits"][0]["message"]
    assert "echo-k1" not in pr["body"] and "Echo-Mark: " + mark in pr["body"]
    assert live.urls == [SITE + "/blog/kak-vybrat/"]
    writes = len(gh.writes())
    again = ch.publish(item())  # повтор после обрыва: тот же PR, ни одной записи
    assert again.external_id == "1" and again.revision == res.revision
    assert len(gh.writes()) == writes and len(gh.prs) == 1
    assert gh.branches["main"]["files"] == {}  # в ветку по умолчанию ничего не пишется


def test_address_taken_rejects_and_unanswered_site_waits():
    gh = FakeGitHub()
    with pytest.raises(Rejected) as e:
        channel(gh, Live(live_page.OK)).publish(item())
    assert "slug_taken" in str(e.value) and "200" in str(e.value)
    with pytest.raises(NotSent) as e:
        channel(gh, Live(live_page.NOT_READY)).publish(item())
    assert not isinstance(e.value, Rejected) and e.value.retry_after == 15 * 60
    with pytest.raises(NotSent):
        channel(gh, Live(RuntimeError("dns"))).publish(item())
    assert gh.writes() == []  # адрес не проверен: ветка не создается


def test_address_checked_only_before_branch_exists():
    gh, live = FakeGitHub(), Live()
    gh.fail.append(("POST", r"/pulls$", 500))  # первая попытка оборвалась на создании PR
    with pytest.raises(Unknown):
        channel(gh, live).publish(item())
    gh.fail.clear()
    live.result = live_page.OK  # страница уже появилась (например, выкладка): своя ветка есть, адрес не перепроверяется
    assert channel(gh, live).publish(item()).external_id == "1"
    assert len(live.urls) == 1


def test_foreign_file_in_base_is_slug_taken():
    gh = FakeGitHub()
    gh.foreign_file("src/content/blog/kak-vybrat.mdx", b"---\ntitle: x\n---\n")
    with pytest.raises(Rejected) as e:
        channel(gh).publish(item())
    assert "slug_taken" in str(e.value)
    gh2 = FakeGitHub()
    gh2.foreign_file(PATH, b"---\ntitle: x\n---\n")
    with pytest.raises(Rejected):
        channel(gh2).publish(item())


def test_foreign_commit_in_round_branch_is_conflict_and_nothing_written():
    gh = FakeGitHub()
    gh.branches["echo/kak-vybrat"] = {"head": "f" * 40, "files": {}, "commits": []}
    gh.foreign_file("README.md", b"x", branch="echo/kak-vybrat")
    before = len(gh.writes())
    with pytest.raises(Rejected) as e:
        channel(gh).publish(item())
    assert "branch_conflict" in str(e.value) and len(gh.writes()) == before and not gh.prs


def test_secret_change_makes_old_branch_foreign():
    """Issue #589, п. 5: после смены ECHO_MARKER_SECRET метка прошлой попытки не распознается."""
    gh = FakeGitHub()
    gh.fail.append(("POST", r"/pulls$", 500))
    with pytest.raises(Unknown):
        channel(gh).publish(item())
    gh.fail.clear()
    with pytest.raises(Rejected) as e:
        channel(gh, secret=b"n" * 32).publish(item())
    assert "branch_conflict" in str(e.value)


def test_access_errors_mark_access_problem():
    for status, reason in ((401, "token_invalid"), (403, "forbidden"), (301, "repo_moved")):
        gh, problems = FakeGitHub(), []
        gh.fail.append(("PUT", r"/contents/", status))
        with pytest.raises(AccessProblem) as e:
            channel(gh, problems=problems).publish(item())
        assert e.value.reason == reason and problems == [reason]
        assert TOKEN not in str(e.value)


def test_renamed_repo_is_repo_moved():
    gh, problems = FakeGitHub(), []
    gh.full_name = "acme-web/new-site"
    with pytest.raises(AccessProblem):
        channel(gh, problems=problems).publish(item())
    assert problems == ["repo_moved"]


def test_rate_limit_is_notsent_with_pause():
    gh = FakeGitHub()
    gh.fail.append(("GET", r"/pulls$", 429))
    with pytest.raises(NotSent) as e:
        channel(gh).publish(item())
    assert not isinstance(e.value, Rejected)


def test_closed_pr_is_rejected_and_new_round_uses_new_branch():
    gh = FakeGitHub()
    ch = channel(gh)
    ch.publish(item())
    gh.close(1)
    with pytest.raises(Rejected) as e:
        ch.publish(item())
    assert "pr_closed" in str(e.value)
    res = ch.publish(item(repo_round=1))
    assert res.external_id == "2" and gh.prs[2]["head"] == "echo/kak-vybrat-r1"


# ---------- сверка и слежение ----------

def test_reconcile_finds_own_pr_or_reports_nothing():
    gh = FakeGitHub()
    ch = channel(gh)
    assert ch.reconcile(item(), attempt_started_at=NOW, now=NOW).outcome == NOT_FOUND
    ch.publish(item())
    r = ch.reconcile(item(), attempt_started_at=NOW, now=NOW)
    assert r.outcome == FOUND and r.post.external_id == "1" and r.post.remote_status == "awaiting"
    gh.close(1)
    assert ch.reconcile(item(), attempt_started_at=NOW, now=NOW).outcome == AMBIGUOUS
    assert all(m == "GET" for m, _ in gh.calls[-6:])


def test_reconcile_marks_access_problem_when_repo_became_guarded():
    """Своего PR нет, а репозиторий оказался продуктом Echo AI (gh_guard): сверка отмечает доступ клиента
    (needs_action), как follow и merge, и ничего не пишет (приемка «сломай» PR 944, п. 1)."""
    gh = FakeGitHub()
    gh.repo_id = 1488787173  # номер `ech` в запрете gh_guard
    problems = []
    ch = channel(gh, problems=problems)
    r = ch.reconcile(item(), attempt_started_at=NOW, now=NOW)
    assert r.outcome == AMBIGUOUS and "repo_protected" in r.detail
    assert problems == ["repo_protected"] and all(m == "GET" for m, _ in gh.calls)


def test_merged_pr_found_in_base_when_branch_deleted():
    """Автоудаление веток после слияния: свой слитый PR находится по истории пути и метке."""
    gh = FakeGitHub()
    ch = channel(gh)
    first = ch.publish(item())
    gh.merge(1)
    del gh.branches["echo/kak-vybrat"]
    gh.prs[1]["head"] = "deleted"
    res = ch.publish(item())
    assert res.external_id == "1" and res.revision == first.revision and len(gh.prs) == 1


def test_follow_states_and_blob():
    gh = FakeGitHub()
    ch = channel(gh)
    res = ch.publish(item())
    assert ch.follow(item(), "1").state == PR_OPEN
    gh.merge(1)
    fr = ch.follow(item(), "1")
    assert fr.state == PR_MERGED and fr.files_ok and fr.base_blob == res.revision
    assert fr.base_title == "Как выбрать кухню: таблица размеров"
    assert fr.base_fragment and fr.base_fragment in live_page.norm_text("Первый абзац статьи про кухни и размеры, "
                                                                        "длиннее сорока знаков.")


def test_follow_reads_title_from_merged_file_after_owner_edit():
    """Issue #589, п. 1: владелец поправил заголовок в PR, проверка страницы идет по слитому файлу."""
    gh = FakeGitHub()
    ch = channel(gh)
    res = ch.publish(item())
    data = gh.branches["echo/kak-vybrat"]["files"][PATH]
    gh.owner_edit(1, PATH, data.replace("Как выбрать кухню".encode(), "Кухня: как выбрать".encode(), 1))
    gh.merge(1)
    fr = ch.follow(item(), "1")
    assert fr.base_blob != res.revision and fr.base_title.startswith("Кухня: как выбрать") and fr.files_ok


def test_follow_flags_foreign_files_and_other_branch():
    gh = FakeGitHub()
    ch = channel(gh)
    ch.publish(item())
    gh.foreign_file(".github/workflows/x.yml", b"x", branch="echo/kak-vybrat")
    gh.merge(1)
    assert ch.follow(item(), "1").files_ok is False
    gh.prs[2] = {"number": 2, "head": "feature", "base": "main", "state": "closed", "merged_at": "2026-12-10T00:00:00Z",
                 "commits": []}
    gh.branches["feature"] = {"head": "e" * 40, "files": {}, "commits": []}
    from echo_api.publishing.base import ReconcileError
    with pytest.raises(ReconcileError):
        ch.follow(item(), "2")
    with pytest.raises(ReconcileError):
        ch.follow(item(), "0")
    assert ch.follow(item(), "1").state == PR_MERGED and PR_CLOSED == "closed"


# ---------- живая проверка ----------

class Resp:
    def __init__(self, status, text="", url=""):
        self.status, self.text, self.url = status, text, url


class Fetch:
    def __init__(self, resp):
        self.resp = resp

    def get(self, url, limit):
        if isinstance(self.resp, Exception):
            raise self.resp
        if not self.resp.url:
            self.resp.url = url
        return self.resp


def run_check(resp, url=SITE + "/blog/a/", title="", fragment=""):
    return live_page.check(url, title, fragment, fetcher_factory=lambda hosts: Fetch(resp))


def test_live_page_results():
    page = ('<html><head><title>Как выбрать кухню | Acme</title><link rel="canonical" href="%s/blog/a/"></head>'
            "<body><h1>Как выбрать кухню</h1><p>Первый абзац статьи про кухни и размеры, длиннее сорока знаков.</p>"
            "</body></html>" % SITE)
    frag = live_page.fragment_of("<p>Первый абзац статьи про кухни и размеры, длиннее сорока знаков.</p>")
    assert run_check(Resp(404)) == live_page.NOT_FOUND
    assert run_check(Resp(503)) == live_page.NOT_READY
    assert run_check(Resp(200, page)) == live_page.OK
    assert run_check(Resp(200, page), title="Как выбрать кухню", fragment=frag) == live_page.OK
    assert run_check(Resp(200, page), title="Другая статья") == live_page.MISMATCH
    assert run_check(Resp(200, page), title="Как выбрать кухню", fragment="совсем другой текст " * 3) == \
        live_page.MISMATCH
    assert run_check(Resp(200, page, url=SITE + "/"), title="Как выбрать кухню") == live_page.MISMATCH
    assert run_check(Resp(200, page), url="http://acme.example/blog/a/") == live_page.NOT_READY


# ---------- приемка «сломай» PR 596: живые мутации и желательные правки ----------

def test_copied_mark_with_foreign_file_in_round_branch_is_conflict():
    """M4: метка видна в сообщении коммита и копируется соавтором: защита это только проверка файлов ветки."""
    gh = FakeGitHub()
    mark = mark_for(SECRET, "echo-k1", 0)
    gh.commit("echo/kak-vybrat", ".github/workflows/x.yml", b"x", "правка\n\nEcho-Mark: " + mark)
    with pytest.raises(Rejected) as e:
        channel(gh).publish(item())
    assert "branch_conflict" in str(e.value) and not gh.prs


def test_own_pr_with_extra_file_under_copied_mark_is_conflict():
    """M5: PR из ветки раунда с нашей меткой, но с лишним файлом, не считается нашим."""
    gh = FakeGitHub()
    ch = channel(gh)
    ch.publish(item())
    mark = mark_for(SECRET, "echo-k1", 0)
    gh.commit("echo/kak-vybrat", "src/pages/evil.astro", b"x", "еще\n\nEcho-Mark: " + mark)
    with pytest.raises(Rejected) as e:
        ch.publish(item())
    assert "branch_conflict" in str(e.value)
    assert ch.reconcile(item(), attempt_started_at=NOW, now=NOW).outcome == AMBIGUOUS


def test_redirect_to_other_page_is_named():
    """Ж4: сайт уводит неизвестный адрес на главную."""
    gh = FakeGitHub()
    with pytest.raises(Rejected) as e:
        channel(gh, Live(live_page.MISMATCH)).publish(item())
    assert "slug_taken" in str(e.value) and "перенаправляет" in str(e.value)


@pytest.mark.parametrize("slug", ["kak-vybrat\n", "../x", "Kak", "a/b"])
def test_bad_slug_never_reaches_github(slug):
    """Ж3: из slug строятся путь и ветка."""
    gh = FakeGitHub()
    bad = item()
    object.__setattr__(bad, "slug", slug)
    with pytest.raises(Rejected):
        channel(gh).publish(bad)
    assert gh.calls == []


def test_client_never_follows_redirects_or_proxy_env():
    """M19: авторизация не уходит по переадресации и не подменяется переменными окружения."""
    client = GitHubClient(TOKEN, REPO, transport=FakeGitHub().transport())
    assert client._http.follow_redirects is False and client._http._trust_env is False


def test_canonical_to_other_page_is_mismatch():
    """M36."""
    page = ('<html><head><title>Как выбрать кухню</title><link rel="canonical" href="%s/"></head>'
            "<body><h1>Как выбрать кухню</h1></body></html>" % SITE)
    assert run_check(Resp(200, page), title="Как выбрать кухню") == live_page.MISMATCH


def test_line_break_in_first_paragraph_matches_page():
    """Ж1: жесткий перенос <br> на странице дает пробел, фрагмент тоже."""
    html = "<p>Первая строка абзаца про кухни<br>вторая строка абзаца, всего больше сорока знаков</p>"
    frag = live_page.fragment_of(html)
    page = "<html><head><title>Кухни</title></head><body><h1>Кухни</h1>%s</body></html>" % html
    assert "кухни вторая" in frag
    assert run_check(Resp(200, page), title="Кухни", fragment=frag) == live_page.OK


def test_norm_text_typographer_quotes_and_dashes():
    """Хвост Н2 приемки PR 919: типограф сборщика (smartypants Astro) не ломает сверку заголовка и первого абзаца."""
    src = "Don't use \"quotes\" -- or --- dashes"
    page = "Don’t use “quotes” – or — dashes"
    assert live_page.norm_text(src) == live_page.norm_text(page)
    assert live_page.norm_text("a - b") == live_page.norm_text("a – b")
    assert live_page.norm_text("Кухня") != live_page.norm_text("Кухни")


def test_markdown_limit_before_parse(monkeypatch):
    from echo_api.publishing import repo_format

    def render(body):
        return fmt(**CUSTOM).render(slug="s", title="Тема", description="", when=NOW, html="", markdown=body)

    expected = render("я\nтекст")
    monkeypatch.setattr(repo_format, "MAX_FILE_BYTES", len(expected))
    assert render("\r\nя\r\nтекст\r") == expected
    monkeypatch.setattr(repo_format, "_has_raw_html", lambda _: pytest.fail("начался разбор"))
    with pytest.raises(FormatError, match="too_big"):
        render("я\nтекст!")
    monkeypatch.undo()
    monkeypatch.setattr(repo_format, "_has_raw_html", lambda _: pytest.fail("начался разбор"))
    with pytest.raises(FormatError, match="too_big"):
        render("я" * 2_000_000)


# Issue 1706: тело, разбор которого занял бы публикатор на секунды, отклоняется до разбора
@pytest.mark.parametrize("body", [
    "[a](/b) " * 112_500,  # 0,9 МБ ссылок: разбирались 8-11 с
    "[" * 5001, "![" * 2501, "*a* " * 2501, "[" * 20 + "@" * 130_000, "# a\n" * 501, "a\n" * 3001, "a\r" * 3001,
    "слово " * 12_000, ("a.co " * 8 + "\n") * 2999, ("я.я " * 2 + "\n") * 1600, "- # a\n> # a\n" * 251,
    "a" + "|www.a" * 3000, "a" + ("|www.я" + "a" * 35) * 3000, "  http://" * 501, "> a\n" * 51,
    "- > a\n" * 26 + "1. > a\n" * 25, ">" * 51 + "a", "[a]: /b\n> [a]: /b\na.ru-" * 444, "\n**\n=\n   > # www.>" * 400,
], ids=["links", "brackets", "images", "emphasis", "at-signs", "headings", "lines", "cr-lines", "bytes", "domains",
        "cyrillic-domains", "nested-headings", "glued", "glued-long", "schemes",
        "quotes", "quotes-in-lists", "deep-quote", "quote-references", "quote-headings"])
def test_heavy_markdown_rejected_before_parse(monkeypatch, body):
    from echo_api.publishing import md_weight, repo_format, repo_reach

    for module, name in ((repo_format, "_has_raw_html"), (repo_format, "_unsafe_link"),
                         (repo_format, "_template_syntax"), (md_weight, "_links_size")):
        monkeypatch.setattr(module, name, lambda *a, **k: pytest.fail("начался разбор"))
    monkeypatch.setattr(repo_format.mdrender, "render_markdown", lambda *a, **k: pytest.fail("начался разбор"))
    with pytest.raises(FormatError, match="too_big"):
        repo_format.markdown_body(body)
    assert fmt(**CUSTOM).body_html(body) == ""  # крупный файл сайта при сверке тоже не разбирается
    assert repo_reach._html(body) == ""  # и при проверке доставки статей


@pytest.mark.parametrize("use", ["[a] ", "![a] "], ids=["link", "image"])
def test_reference_expansion_rejected_before_render(monkeypatch, use):
    """Один длинный адрес в определении раскрывается в каждое упоминание: 125 КБ давали 0,5 ГБ и 12 с."""
    from echo_api.publishing import repo_format

    body = "[a]: /" + "x" * 100_000 + "\n\n" + use * 1000
    monkeypatch.setattr(repo_format.mdrender, "render_markdown", lambda *a, **k: pytest.fail("начался разбор"))
    with pytest.raises(FormatError, match="too_big"):
        repo_format.markdown_body(body)
    assert fmt(**CUSTOM).body_html(body) == ""


def test_markdown_at_limits_passes_unchanged():
    from echo_api.publishing import repo_format as rf

    marks = "a*" * rf.MAX_MD_MARKS + "a"
    headings = "# a\n" * (rf.MAX_MD_HEADINGS - 1) + "# a"
    lines = "a\n" * (rf.MAX_MD_LINES - 1) + "a"
    dots = "a. " + "a.a " * rf.MAX_MD_DOTS + "a"
    size = "a" * rf.MAX_MD_BYTES
    address = "/" + "x" * (rf.MAX_MD_BYTES // 2 - 1)  # два раскрытия ровно у предела
    refs = "[a]: " + address + "\n\n[a] [a]"
    for body in (marks, headings, lines, dots, size, refs, "#" * 1040 + "\n\nтекст"):
        assert rf.markdown_body(body) == body
    for body in (marks + "*", headings + "\n#", lines + "\na", dots + " a.a", size + "a",
                 "я" * (rf.MAX_MD_BYTES // 2 + 1), refs + " [a]"):
        with pytest.raises(FormatError, match="too_big"):
            rf.markdown_body(body)


@pytest.mark.parametrize("mark", list("[]<>*_`~!|&#{}$%+-:=@\\^"))
def test_every_markup_mark_counts(mark):
    from echo_api.publishing import repo_format as rf

    assert rf.too_heavy((mark + " ") * (rf.MAX_MD_MARKS + 1))


def test_glued_and_reference_limits():
    from echo_api.publishing import repo_format as rf

    for mark in "$+<=>^`|\uff5c":
        run = mark + "a" * (rf.MAX_MD_GLUED - 1)
        assert rf._glued(run) == rf.MAX_MD_GLUED
    at_limit = "|" + "a" * (rf.MAX_MD_BYTES // 2) + " "  # отрезки считаются по отдельности
    assert not rf.too_heavy(at_limit)
    assert not rf.too_heavy("a|b " * 2000)
    assert not rf.too_heavy("> a\n" * rf.MAX_MD_QUOTES + "2 больше 1: a -> b\n" * 100)  # `>` внутри строки не в счет
    assert rf.too_heavy("|" * 1300 + "a" * 100)
    assert not rf.too_heavy("://" * rf.MAX_MD_SCHEMES)
    long = "x" * 100_000
    assert rf.too_heavy('[a]: /u "' + long + '"\n\n' + "[a] " * 2)  # подпись ссылки тоже раскрывается
    assert rf.too_heavy("[a]: /" + long + "\n\n" + "![[a]](/i.png) " * 2)  # и ссылка внутри подписи картинки
