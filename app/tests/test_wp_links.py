"""Внутренняя ссылка в тексте старой записи WordPress (Issue #1590, этап 2): место, вставка, проверка. Чистые функции,
без базы. Плагин собирает и убирает ту же ссылку сам, здесь его код сверяется с нашим до байта; на настоящем WordPress
путь проходит test_wp_stand_setup_live.py."""

import json
import random
import shutil
import subprocess
import time

import pytest
from test_wp_plugin_form import PLUGIN

from echo_api.publishing import wp_links as wl
from echo_api.publishing.page_file import PageFileError

URL = "https://client.example/dostavka-kuhni/"
TOPIC = "Доставка и сборка кухни"
P = "<p>В цену входят доставка и сборка кухни по городу.</p>"


def found(raw, topic=TOPIC):
    return [(p.style, p.words) for p in wl.places(raw, topic)]


def linked(raw, n=0, topic=TOPIC):
    return wl.add(raw, wl.places(raw, topic)[n], URL)


def test_words_become_a_link_and_nothing_else_changes():
    raw = "<h2>Цена</h2>\n%s\n<iframe src=\"https://v.example/1\"></iframe><script>var a = '<p>';</script>" % P
    assert linked(raw) == raw.replace("доставка и сборка кухни", '<a href="%s">доставка и сборка кухни</a>' % URL)
    place = wl.places(raw, TOPIC)[0]
    assert (place.before, place.after) == ("В цену входят ", " по городу.")


@pytest.mark.parametrize(
    "raw,want",
    [
        ("Первый абзац.\n\nВторой абзац.", "Первый абзац.\n\nВторой абзац.\n\nЧитайте также: LINK."),
        (
            "Первый.\r\n\r\nПро кухни.\r\n\r\n<h2>Дальше</h2>",
            "Первый.\r\n\r\nПро кухни.\r\n\r\nЧитайте также: LINK.\r\n\r\n<h2>Дальше</h2>",
        ),
        ("<p>Про кухни.</p><p>Другое.</p>", "<p>Про кухни.</p>\n<p>Читайте также: LINK.</p><p>Другое.</p>"),
        (
            '<!-- wp:paragraph -->\n<p>Про кухни.</p>\n<!-- /wp:paragraph -->\n\n'
            '<!-- wp:image {"id":1} -->\n<img src="a.png">\n<!-- /wp:image -->',
            "<!-- wp:paragraph -->\n<p>Про кухни.</p>\n<!-- /wp:paragraph -->\n\n"
            "<!-- wp:paragraph -->\n<p>Читайте также: LINK.</p>\n"
            '<!-- /wp:paragraph -->\n\n<!-- wp:image {"id":1} -->\n<img src="a.png">\n<!-- /wp:image -->',
        ),
    ],
)
def test_new_line_follows_the_markup_of_the_post(raw, want):
    assert linked(raw) == want.replace("LINK", '<a href="%s">%s</a>' % (URL, TOPIC))


@pytest.mark.parametrize(
    "raw",
    [
        "<p>Есть <a href='/x/'>ссылка</a>, доставка и сборка кухни.</p>",
        "<ul><li>доставка и сборка кухни</li></ul>",
        "<table><tr><td><p>доставка и сборка кухни</p></td></tr></table>",
        "<div>%s</div>" % P,
        "<blockquote>%s</blockquote>" % P,
        "<h2>доставка и сборка кухни</h2>",
        "<p>доставка и сборка кухни:</p>",
        "<p>[price] доставка и сборка кухни</p>",
        "[spoiler]%s[/spoiler]" % P,
        '[su_box title="<b>x</b>"]%s[/su_box]' % P,
        "[spoiler]\n\nдоставка и сборка кухни\n\n[/spoiler]",
        "<p style='display:none'>доставка кухни</p>",
        "<p>доставка и сборка кухни https://a.example/</p>",
        "<pre>доставка и сборка кухни</pre>",
        "<script>доставка кухни</script>",
        "<!-- wp:group -->\n<div>%s</div>\n<!-- /wp:group -->" % P,
        "<!-- wp:paragraph -->\n<p>a</p>\n<!-- /wp:paragraph -->\nдоставка кухни"[33:],
        "<h2>Источники</h2>%s" % P,
        "<h2>Источники</h2><h3>Книги</h3>%s" % P,
        "<p><strong>Источники</strong></p>%s" % P,
        "<p>Источники:</p>%s" % P,
        "<p>доставка <strong>и сборка</p>",
        "<a href='/x/'>\n\nдоставка и сборка кухни\n\n</a>",
        "<p>доставка и сборка кухни<img src='a.png'></p>",
        "<p>5 < 6 доставка кухни</p>",
        "",
        "<p></p>",
        "<p>&nbsp;</p>",
        "<button>доставка и сборка кухни</button>",
        "текст <div>x</div>"[7:],
        "<p>доставка и сборка кухни<div>x</div></p>",
    ],
)
def test_no_place_outside_a_plain_top_level_paragraph(raw):
    assert found(raw) == []


@pytest.mark.parametrize("before", ["<button/>", "<summary/>", "<button>да", "<script/>", "[ ", "<p>см. [1</p>"])
def test_no_place_below_what_the_browser_or_the_plugin_reads_as_open(before):
    """Кнопку с косой чертой браузер считает открытой, а после одиночной «[» плагин ссылку не ставит (#1590)."""
    if before == "<script/>":
        with pytest.raises(PageFileError):
            wl.places(before + P, TOPIC)
        return
    assert found(before + P) == [] and found(P + before)
    closed = {"[ ": "]", "<p>см. [1</p>": "<p>и 2]</p>", "<summary/>": "</summary>"}.get(before, "</button>")
    assert found(before + closed + P)


def test_place_between_a_lone_bracket_and_its_end_in_old_text():
    """Старый редактор: один кусок текста на много абзацев. До «]» плагин ссылку не ставит, после ставит."""
    bare = P[3:-4]
    assert found("[ абзац.\n\n" + bare + "\n\nконец ] вот.\n\n") == []
    assert found("[ абзац.\n\nконец ] вот.\n\n" + bare) and found(bare + "\n\n[ абзац")


def test_long_and_broken_markup_does_not_take_seconds():
    """Тысячи незакрытых тегов: отказ; длинная обычная статья разбирается до конца."""
    for bit in ("<b>слово\n\n", "<div>слово ", "<b>x</i>\n\n"):
        with pytest.raises(PageFileError) as e:
            wl.places(bit * 9000, TOPIC)
        assert e.value.code == "unclear_body"
    text, began = "доставка <b>x</b> да <i>y</i>\n\n" * 6000, time.monotonic()
    assert len(wl.places(text, TOPIC)) >= 6000 and time.monotonic() - began < 10


@pytest.mark.parametrize("before", [
    "<!--more-->", "<!-- заметка -->\n", "<hr>", "<p>Слева<br>справа.</p>", "<p><em>Слева</em>.</p>",
    "<p>[price] слева</p>", '<!-- wp:latest-posts /-->\n', "<!-- wp:group -->\n<div>x</div>\n<!-- /wp:group -->\n",
])
def test_ordinary_neighbours_do_not_close_the_post(before):
    """Обычная разметка по соседству не должна прятать хороший абзац: иначе сотрудник получит отказ без причины."""
    good = "<!-- wp:paragraph -->\n%s\n<!-- /wp:paragraph -->" % P if "wp:" in before else P
    assert (wl.WRAP, "доставка и сборка кухни") in [(style, words.lower()) for style, words in found(before + good)]


def test_shortcode_without_a_pair_does_not_hide_the_text_below():
    assert found("[gallery]\n\nДоставка и сборка кухни.")


@pytest.mark.parametrize(
    "raw,code",
    [
        ("<p>доставка <!-- кухни</p>", "unclear_body"),
        ("<p>доставка</p><script>x", "unclear_body"),
        ('<p title="x>доставка</p>', "unclear_body"),
        ("<p>доставка</p><![CDATA[x]]>", "unclear_body"),
        ("<?php x ?><p>доставка</p>", "unclear_body"),
        ("<p>доставка</p><textarea>", "unclear_body"),
        ("[su_box title=<b>x</b>]%s[/su_box]" % P, "unclear_body"),
        ("ы" * 131_073, "too_big"),
    ],
)
def test_markup_without_clear_borders_is_refused(raw, code):
    with pytest.raises(PageFileError) as e:
        wl.places(raw, TOPIC)
    assert e.value.code == code


def test_words_near_tags_entities_and_soft_hyphens():
    assert (
        found("<p>Наша <strong>доставка кухни</strong>.</p>")[0][0] == wl.HTML
    )  # вплотную к тегу слово может продолжаться
    assert found("<p>до&shy;ставка кухни.</p>")[0][0] == wl.HTML
    assert found("<p>&laquo;доставка кухни&raquo;&nbsp;есть</p>")[0] == (wl.WRAP, "доставка кухни")
    assert found("<p>доставка&nbsp;кухни есть</p>")[0][0] == wl.HTML


def test_sources_section_ends_with_the_next_heading():
    assert found("<h2>Источники</h2><p>Книга.</p><h3>Еще</h3><p>Книга.</p><h2>Цена</h2>%s" % P)[0][0] == wl.WRAP


def test_order_best_words_then_line_then_weak_words():
    raw = "<p>Быстрая доставка кухни.</p>" + P
    assert [s for s, _ in found(raw)] == [wl.WRAP, wl.WRAP, wl.HTML, wl.HTML]
    assert found(raw)[0][1] == "доставка и сборка кухни"
    weak = found("<p>Быстрая доставка кухни.</p>", "Доставка кухни, сборка шкафов, замер")
    assert [s for s, _ in weak] == [wl.HTML, wl.WRAP]


def test_title_with_signs_of_markup_is_safe():
    raw = "<p>Про кухни.</p>"
    out = linked(raw, topic='Кухни & <b>"шкафы"</b> [2026] 🙂?')
    assert out.endswith("Кухни &amp; b шкафы /b 2026 ?</a></p>") and "<b>" not in out and "🙂" not in out


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        'https://a.example/"x',
        "https://a.example/?p=1",
        "https://a.example/<b>",
        "https://a.example",
        "//a.example/x/",
        "https://a.example/кухня/",
    ],
)
def test_address_that_does_not_fit_an_attribute(url):
    with pytest.raises(PageFileError, match="bad_target"):
        wl.add(P, wl.places(P, TOPIC)[0], url)


@pytest.mark.parametrize("at", [2, len(P) - 3])
def test_second_check_catches_a_wrong_place(at):
    """Рубеж не зависит от подбора: место внутри тега или комментария он не пропускает."""
    place = wl.Place(wl.TEXT, at, "Кухни", "", "")
    with pytest.raises(PageFileError, match="bad_place"):
        wl.add(P, place, URL)
    with pytest.raises(PageFileError, match="bad_place"):
        wl.add("<!-- a -->" + P, wl.Place(wl.HTML, 6, "Кухни", "", ""), URL)


def test_has_knows_all_spellings():
    base = "https://client.example/staraya/"
    for href in (
        '"%s"' % URL,
        "'/dostavka-kuhni'",
        "../dostavka-kuhni/",
        '"http://www.client.example/dostavka%2Dkuhni/#a"',
    ):
        assert wl.has("<a class=x href=%s>x</a>" % href, URL, base), href
    for href in ('"https://other.example/dostavka-kuhni/"', '"/dostavka-kuhni-2/"', '"https://[bad/"', '""'):
        assert not wl.has("<a href=%s>x</a>" % href, URL, base), href
    assert not wl.has(P + URL, URL, base) and not wl.has(
        '<link href="%s"><a data-href="%s">x</a>' % (URL, URL), URL, base
    )


def test_paragraph_is_looked_for_the_way_wordpress_shows_it():
    para = 'Цена "под ключ" - 10 тысяч'
    page = wl.page_words
    assert wl.in_page(para, page("<div><p>Цена &#171;под <b>ключ</b>&#187; &#8212; 10<br />тысяч.</p></div>"))
    assert not wl.in_page(para, page("<p>Цена под ключ 10 тысячи</p>")) and not wl.in_page("...", page("<p>...</p>"))


# ---------- тот же расчет в плагине ----------

BITS = [
    "<p>Быстрая доставка кухни.</p>",
    P,
    "\n\n",
    "\r\n\r\n",
    "Доставка и сборка кухни без тегов",
    "<h2>Цена</h2>",
    "<hr>",
    "<!-- wp:paragraph -->\n<p>Сборка кухни 🙂 &amp; замер</p>\n<!-- /wp:paragraph -->",
    "<script>if (a < b) x = '<a ';</script>",
    '<iframe src="https://v.example/?a=1&b=2"></iframe>',
    '[gallery ids="1"]',
    "<p>Наша <em>быстрая</em> доставка кухни \\ тест</p>",
    "<ul><li>доставка кухни</li></ul>",
    "<p>доставка <a href='/x/'>кухни</a></p>",
    "<div class='a'>сборка кухни</div>",
    "it's",
    '<a name="top" />',
    "</a>",
    "<p>5 < 6 и <3</p>",
    "<p>a < b</p>",
    '<img alt="a > b">',
    '[su_box title="<b>x</b>"]Доставка кухни[/su_box]',
    "[video title='a > b']",
    "[ ",
    " ]",
    "<p>см. [1</p>",
    "<p>и 2] дальше</p>",
    "<button/>",
    "<summary/>",
    "</button>",
]
RUN = r"""
define('ABSPATH', '/');
function add_action() {}
function add_filter() {}
function plugin_basename() { return 'x'; }
function register_deactivation_hook() {}
function home_url($p) { return 'https://client.example' . $p; }
$in = json_decode(stream_get_contents(STDIN), true);
require $argv[1];
$out = array();
foreach ($in['cases'] as $c) {
    $new = echo_ai_connect_link_apply($c['ask'], $c['text'], false);
    $out[] = array($new, $new === null ? null : echo_ai_connect_link_apply($c['ask'], $new, true));
}
echo json_encode($out);
"""


def plugin(cases):
    done = subprocess.run(
        ["php", "-r", RUN, str(PLUGIN)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        input=json.dumps({"cases": cases}),
    )
    assert done.returncode == 0, done.stderr[-500:] + done.stdout[-500:]
    return json.loads(done.stdout)


def ask(raw, place, **over):
    return {"style": place.style, "words": place.words, "url": URL, "at": len(raw[: place.at].encode()), **over}


@pytest.mark.skipif(shutil.which("php") is None, reason="нет php")
def test_plugin_builds_the_same_text_and_returns_the_old_one():
    rnd, cases, want = random.Random(1590), [], []
    for _ in range(1300):
        raw = "".join(rnd.choice(BITS) for _ in range(rnd.randint(1, 7)))
        for place in wl.places(raw, rnd.choice([TOPIC, "Кухни & шкафы?", "Замер…"])):
            cases.append({"text": raw, "ask": ask(raw, place)})
            want.append([wl.add(raw, place, URL), raw])
    assert len({c["ask"]["style"] for c in cases}) == 4 and len(cases) > 500
    assert plugin(cases) == want


@pytest.mark.skipif(shutil.which("php") is None, reason="нет php")
def test_plugin_takes_nothing_but_one_link_of_its_own_site():
    good = ask(P, wl.places(P, TOPIC)[0])
    line = {**good, "style": "html", "at": len(P.encode())}
    bad = [
        {**good, "url": u}
        for u in (
            "https://evil.example/x/",
            "https://client.example.evil.example/",
            "javascript:alert(1)",
            "https://client.example/",
            URL + '" onclick="x',
            URL + "?a=1",
            URL + "\n",
        )
    ]
    bad += [{**line, "words": w} for w in ("<script>x</script>", 'a" b', "[x]", "", "a\nb", "ы" * 201, "\\")]
    bad += [
        {**good, "at": good["at"] + 1},
        {**good, "at": -1},
        {**good, "at": 10**9},
        {**good, "at": "3"},
        {**good, "words": "другие слова"},
        {**good, "style": "x"},
        {**line, "at": 1},
        {k: v for k, v in good.items() if k != "url"},
        {**good, "words": ["x"]},
    ]
    assert plugin([{"text": P, "ask": a} for a in bad]) == [[None, None]] * len(bad)
    for text in (
        "<a href='/x/'>%s",
        "<script>%s",
        "<!-- %s",
        "<div title='%s",
        "<style>%s",
        "<textarea>%s",
        '<img alt="a > %s">',
        "[video title='%s']",
        "<title>%s</title>",
        "<noscript>%s</noscript>",
        "<select><option>%s",
        "<pre><code>x</code> %s",
        "<button>%s",
        "<svg/>%s",
    ):
        raw = text % "доставка кухни"
        inside = {**good, "words": "доставка", "at": text.index("%")}
        assert (
            plugin([{"text": raw, "ask": inside}, {"text": raw, "ask": {**line, "at": text.index("%")}}])
            == [[None, None]] * 2
        ), text


@pytest.mark.skipif(shutil.which("php") is None, reason="нет php")
def test_plugin_removes_only_the_link_with_the_same_words():
    place = wl.places(P, TOPIC)[0]
    good, new = ask(P, place), wl.add(P, place, URL)
    done = subprocess.run(
        ["php", "-r", RUN.replace("$c['text'], false", "$c['text'], true"), str(PLUGIN)],
        capture_output=True,
        text=True,
        check=True,
        input=json.dumps(
            {"cases": [{"text": new, "ask": a} for a in (good, {**good, "words": "ж" * len(place.words)})]}
        ),
    )
    assert [row[0] for row in json.loads(done.stdout)] == [P, None]


@pytest.mark.parametrize("text, seen", [
    ("а <!-- б --> в", "а в"), ("а <!-- б --> в <!-- г", "а в <!-- г"), ("<!-- а", "<!-- а"),
    ("<!--а--><!--б-->в", "в"), ("-->а<!--", "-->а<!--"), ("а<!-->б", "а б"),
])
def test_comments_are_not_shown(text, seen):
    assert wl.shown(text) == seen


def test_unclosed_comments_do_not_hold_the_server():
    began = time.process_time()
    wl.shown("-->" + "<!-- " * 50_000)
    assert time.process_time() - began < 3
