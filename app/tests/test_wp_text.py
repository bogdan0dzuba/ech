"""Новый текст старой записи WordPress (Issue #1590, этап 4): что в прежнем тексте вставка, как собирается новый. Чистые
функции, без базы. Плагин собирает тот же текст сам, его код сверяется с нашим до байта; права WordPress и настоящую
чистку разметки проверяет test_wp_stand_setup_live.py."""
import json
import random
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest
from test_wp_links import BITS
from test_wp_plugin_form import PLUGIN

from echo_api.publishing import wp_text as wt
from echo_api.publishing.page_file import PageFileError

VIDEO = '<figure class="wp-block-embed"><iframe src="https://www.youtube.com/embed/1"></iframe></figure>'
VIDEO = "<!-- wp:embed {\"url\":\"https://youtu.be/1\"} -->\n%s\n<!-- /wp:embed -->" % VIDEO
FORM = '[contact-form-7 id="5" title="Заявка"]'
PHOTO = '<!-- wp:image {"id":3} -->\n<figure class="wp-block-image"><img src="https://client.example/a.jpg" alt=""/></figure>\n<!-- /wp:image -->'
SCRIPT = '<div id="calc"></div><script>calc("#calc", "Привет");</script>'
P1 = "<!-- wp:paragraph -->\n<p>Наша компания давно делает кухни на заказ.</p>\n<!-- /wp:paragraph -->"
P2 = "<p>Звоните нам, мы работаем каждый день и ответим на вопросы.</p>"
OLD = "\n\n".join([P1, PHOTO, VIDEO, P2, FORM, SCRIPT])
LONG = "Кухню выбирают в три шага: снять размеры, решить, где плита и мойка, и только потом смотреть фасады. " * 6
DRAFT = "%s\n\n## Как проходит сборка\n\nНа видео мастера собирают кухню.\n\n{{вставка 2}}\n\n- размер стен\n- высота\n" % LONG


def kinds(raw):
    return [(p.kind, raw[p.start:p.end]) for p in wt.parts(raw)]


def code(fn, *args):
    with pytest.raises(PageFileError) as e:
        fn(*args)
    return e.value.code


def test_text_is_replaced_and_everything_else_is_an_insert():
    assert kinds(OLD) == [("plain", P1), ("soft", PHOTO), ("must", VIDEO), ("plain", P2), ("must", "\n\n".join([FORM, SCRIPT]))]
    assert wt.inserts(OLD) == [
        {"n": 1, "what": "картинка (client.example)", "must": False},
        {"n": 2, "what": "видео (www.youtube.com)", "must": True},
        {"n": 3, "what": "форма", "must": True}]
    assert wt.words(OLD) == 17


@pytest.mark.parametrize("piece", [
    VIDEO, FORM, SCRIPT, "<iframe src=x></iframe>", "<form><input></form>", "<style>p{}</style>", "<svg><path/></svg>",
    "<video src=a.mp4></video>", "[su_box]Текст[/su_box]", "<noscript>x</noscript>", "<canvas></canvas>", "<!-- особое -->",
    '<!-- wp:gallery-pro/x {"a":1} /-->', "<!-- wp:html --><b>x</b><!-- /wp:html -->", "<p onclick='x()'>Цена</p>",
    '<p data-popup="order">Звонок</p>', '<p><span class="popup-open">Заявка</span></p>', '<p>Есть <span data-call="1">вопрос</span></p>',
    '<blockquote class="twitter-tweet"><p>Пост</p></blockquote>', '<blockquote data-id="3">Пост</blockquote>',
    '<div id="widget"></div>', '<div data-token="1">Отзывы</div>', '<div class="calc"></div>', '<a data-popup="1">Заказать</a>',
    "<p>https://youtu.be/abc</p>", "https://youtu.be/abc", "<p>Ролик:\nhttps://youtu.be/abc\nСмотрите.</p>",  # WordPress делает из строки плеер
    '[3d-flip-book id="1"]', "[_form id=1]", '<a href="javascript:order()">Заказать</a>', '<p id="calc"></p>', '<ul id="tabs"></ul>',
    '<span id="price">100</span>', '<a class="popmake-12" href="#">Заказать</a>', '<a class="popup" href="#order">Заказать</a>',
    '<a class="popup">Заказать</a>', '<img src="x" onclick="order()">', '<table><tr><td onclick="x()">1</td></tr></table>',
    "<custom-tag>x</custom-tag>", "<button>Купить</button>", "<details><summary>x</summary></details>",
])
def test_what_may_be_alive_always_stays(piece):
    raw = "<p>Один.</p>\n%s\n<p>Два.</p>" % piece
    assert kinds(raw) == [("plain", "<p>Один.</p>"), ("must", piece), ("plain", "<p>Два.</p>")]


@pytest.mark.parametrize("piece", [
    '<p class="lead" style="color:red">Цена <a href="/x/">тут</a>, <b>да</b></p>', "<h2>Цена</h2>", "<ul><li>раз</li><li>два</li></ul>",
    "<blockquote><p>Цитата</p></blockquote>", "Абзац без тегов", "<!-- wp:list --><ul><li>x</li></ul><!-- /wp:list -->",
    '<div class="text"><p>Абзац</p></div>', "<hr/>", "<!--noindex-->", "<pre>код</pre>",
    '<h2 id="cena"><span id="toc-1">Цена</span></h2>', '<b id="docs-internal-guid-1">Цена</b>', '<p>Сайт https://client.example/ открыт</p>',
    '<a class="btn" href="/x/">Цена</a>', '<a href="#cena">Цена</a>', "Сноска [1], срок [2-3 дня], [прим. ред.]",
])
def test_plain_text_is_replaced(piece):
    raw = "<p>Один.</p>\n\n%s\n\n<p>Два.</p>" % piece
    assert {kind for kind, _ in kinds(raw)} == {"plain"}


@pytest.mark.parametrize("piece", [PHOTO, "<table><tr><td>1</td></tr></table>", '[caption id="a"]<img src="x">Вид[/caption]',
                                   '[gallery ids="1,2"]', '<p><img src="x" onerror="x()" onload="y()"></p>', "<!--nextpage-->",
                                   "<!-- wp:nextpage -->\n<!--nextpage-->\n<!-- /wp:nextpage -->", '<img data-id="3" id="p" src="x">'])
def test_pictures_and_tables_may_be_left_out(piece):
    raw = "<p>Один.</p>\n%s\n<p>Два.</p>" % piece
    assert [kind for kind, _ in kinds(raw)] == ["plain", "soft", "plain"]


@pytest.mark.parametrize("raw", ["<p>a</p><!-- wp:x", "<p>a</p>[/su_box]", "<p>a</p><!-- /wp:group -->", "<p>\x00</p>", "a\ud800", "<p>a</p>[3d x]\n\nб\n\n[/3d]"])
def test_unclear_markup_is_a_refusal(raw):
    assert code(wt.parts, raw) == "unclear_body"


@pytest.mark.parametrize("raw, want", [
    ("<p>Один.\n<div><iframe></iframe></div>\n<p>Два.<h2>Цена</h2>", ["plain", "must", "plain", "plain"]),  # </p> не закрыли
    ("Один.\n\n<img src='x'>\n\nДва.", ["plain", "soft", "plain"]), ("[su_map]Один.", ["must", "plain"]),
    ("</div>\n<p>Один.</p></strong>", ["plain", "plain", "plain"]),
])
def test_careless_markup_is_still_divided(raw, want):
    assert [kind for kind, _ in kinds(raw)] == want


def test_endless_nesting_is_a_refusal():
    assert code(wt.parts, "<div>" * 1000) == "unclear_body"


def test_new_text_keeps_the_inserts_and_says_what_goes_away():
    new = wt.rewrite(OLD, DRAFT)
    assert [kind for kind, _ in kinds(new.after)][-1] == "must" and new.after.endswith("\n\n" + FORM + "\n\n" + SCRIPT)
    assert new.after.index("собирают кухню.") < new.after.index(VIDEO) < new.after.index("размер стен")
    assert (new.dropped, new.moved) == (["картинка (client.example)"], ["форма"])
    for gone in (PHOTO, P2, "давно делает"):
        assert gone not in new.after
    assert wt.words(new.after) > 100 and wt.visible(new.after, new.after) and not wt.visible(new.after, OLD)
    # куски для плагина: из прежнего текста берутся только места, сам он не отправляется
    sent = json.dumps(new.parts, ensure_ascii=False)
    assert "youtube" not in sent and "calc" not in sent and "contact-form" not in sent
    data = OLD.encode()
    assert "".join(p.get("text") or data[p["at"]:p["at"] + p["len"]].decode() for p in new.parts) == new.after


def test_announcement_border_stays_after_the_first_paragraph():
    for more in ("<!--more-->", "<!-- wp:more -->\n<!--more-->\n<!-- /wp:more -->", "<!--more Читать-->"):
        raw = "\n\n".join([P1, more, P2, FORM])
        assert ("more", more) in kinds(raw)
        new = wt.rewrite(raw, LONG + "\n\nВторой абзац.")
        assert new.after.index("смотреть фасады. </p>".replace(" <", "<")) < new.after.index(more) < new.after.index("Второй абзац")
        assert new.after.count("<!--more") == 1


@pytest.mark.parametrize("draft, want", [
    ("Коротко", "draft_short"), ("## " + LONG, "draft_short"), ("{{вставка 2}}", "draft_short"),
    (LONG + "\n\n![](https://x.example/a.jpg)", "draft_images"), ("a" * 100_001, "draft_long"),
    (LONG + "[чат](tg://resolve?domain=x)", "draft_link"), (LONG + "[x](uslugi/kuhni)", "draft_link"), (LONG + "[x](/a::b)", "draft_link"),
    (LONG + "\n\n{{вставка 9}}", "insert_unknown"), (LONG + "\n\n{{вставка 2}}\n\n{{вставка 2}}", "insert_unknown"),
    (LONG + " {{вставка 2}}", "insert_place"), (LONG + "\n\n- пункт\n- {{вставка 2}}", "insert_place"),
    (LONG + "\n\n> цитата\n> {{ВСТАВКА 2}}", "insert_place"),
])
def test_draft_that_cannot_be_placed_is_refused(draft, want):
    assert code(wt.rewrite, OLD, draft) == want


@pytest.mark.parametrize("raw, want", [
    ("<!-- wp:cover -->\n<p>%s</p>\n<!-- /wp:cover -->\n<p>Цена.</p>" % LONG, "text_in_blocks"),
    (VIDEO, "no_text"), ("", "no_text"), ("x" * 1_100_000, "too_big"),
])
def test_posts_we_do_not_rewrite(raw, want):
    assert code(wt.rewrite, raw, DRAFT.replace("{{вставка 2}}", "")) == want


def test_markup_of_the_draft_is_text_and_cannot_bring_code():
    evil = LONG + "\n\n<script>alert(1)</script> <iframe src=x></iframe> [evil_code x=1] <a href='javascript:alert(1)'>x</a> \U0001f600\n\n# Заголовок"
    after = wt.rewrite(P1, evil).after
    for bad in ("<script", "<iframe", "[evil", "<a href='javascript", "\U0001f600", "<h1", " id="):
        assert bad not in after, bad
    assert "&#091;evil_code x=1&#093;" in after and "&#x1f600;" in after and "<h2>Заголовок</h2>" in after


def test_address_alone_does_not_become_a_player():
    """WordPress делает плеер из голого адреса на своей строке, даже внутри примера кода."""
    after = wt.rewrite(P2, LONG + "\n\n```\nпример\nhttps://youtu.be/1\n```\n\n[сайт](HTTPS://client.example/A) `[x](tg://a)`").after
    assert "\nhttps://" not in after and "&#104;ttps://youtu.be/1" in after
    assert '<a href="https://client.example/A">' in after


def test_new_text_of_a_block_post_is_blocks_too():
    """Без блоков WordPress включает расстановку абзацев и рвет ею скрипт, который остался."""
    after = wt.rewrite(P1 + "\n\n" + SCRIPT, LONG + "\n\n## Цена\n\n### Срок\n\n1. раз\n2. два\n\n- три\n\n> цитата").after
    for block in ("<!-- wp:heading -->\n<h2>Цена</h2>\n<!-- /wp:heading -->", '<!-- wp:heading {"level":3} -->\n<h3>Срок</h3>\n<!-- /wp:heading -->',
                  '<!-- wp:list {"ordered":true} -->\n<ol>', "<!-- wp:list -->\n<ul>", "-->\n\n<blockquote>"):
        assert block in after, block
    assert after.startswith("<!-- wp:paragraph -->\n<p>Кухню") and after.endswith(SCRIPT)
    assert {kind for kind, _ in kinds(after)} == {"plain", "must"}
    assert "<!-- wp:" not in wt.rewrite(P2 + SCRIPT, LONG).after


@pytest.mark.parametrize("draft, head", [
    ("> %s\n>\n> Второй.\n\n{{вставка 1}}\n\nАбзац." % LONG, "Абзац.</p>"),  # </p> цитаты это еще не конец абзаца
    ("## Цена\n\n- %s\n\n- Два.\n" % LONG, "</ul>"), ("## Цена\n\n%s\n\nДва." % LONG, "фасады.</p>"),
])
def test_announcement_border_never_cuts_a_quote_or_a_list(draft, head):
    after = wt.rewrite("\n\n".join([P2, "<!--more-->", FORM]), draft).after
    assert after.split("<!--more-->")[0].strip().endswith(head)


def test_announcement_border_inside_a_paragraph():
    raw = "<p>Начало статьи.<!--more--> Продолжение.</p>\n" + FORM
    assert kinds(raw) == [("plain", "<p>Начало статьи."), ("more", "<!--more-->"), ("plain", " Продолжение.</p>"), ("must", FORM)]
    new = wt.rewrite(raw, LONG + "\n\nДва.")
    assert "фасады.</p>\n\n<!--more-->\n\n<p>Два.</p>" in new.after and "Начало" not in new.after


def test_outline_is_a_draft_that_keeps_levels_lists_and_links():
    raw = '<h3>Цена</h3><ol><li>раз<ul><li>а</li></ul></li><li>два</li></ol><p><a href="uslugi/kuhni">Кухни</a> <a href="?p=12">x</a> <a href="tg://a">y</a> <a href="http://[">z</a></p>'
    assert wt.draft(raw, "https://client.example/blog/kuhni/") == (
        "### Цена\n\n1. раз\n    - а\n1. два\n\n[Кухни](https://client.example/blog/kuhni/uslugi/kuhni) "
        "[x](https://client.example/blog/kuhni/?p=12) [y](tg://a) [z](http://[)")
    # пункт без слов не делает следующий за ним примером кода, вставки на местах, граница анонса не попадает
    assert wt.draft("<p>я</p><ul><li><ul><li>а</li></ul></li></ul>\n<!--more-->\n%s\n<h1>Б<br>в</h1>" % VIDEO, "") == "я\n\n- а\n\n{{вставка 1}}\n\n## Б в"


SIGNS = """2026. Год был хорошим|5 * 3 * 2 = 30|Размер 60*40*20 и 30*40*20|цена_за_метр и _подчерк_|# решетка|#хештег|- минус|1) пункт
Скидка ~~10%~~|a &lt;b&gt; c|[скобки] и (скобки)|[x](y) и [x][y]|[x]: https://client.example/|C:\\папка\\файл \\* \\|`код` и `|&gt; больше|---|- - -|+7 900 000-00-00
+ плюс|= равно|===|&#124; труба &#124; еще &#124;|:--|www.site.ru и info@site.ru|! [x](y)|***|**жирно** *курсив*|&amp;copy; и &amp;#169;
https://client.example/a_b_c смотрите|&lt;https://client.example/&gt;|слово<br># решетка<br>===|слово<br>2. два|а<b>*</b>б*|Язык C #|~~~|https://client.example/_a_*|https://client.example/a<b>*</b>*|60*40 ` 5*6*7 `
<a href="/a(1)/">ссылка</a>|<a href="https://w.example/?a=1&amp;copy;=2">[x]</a>|<a href="/x">а]</a>(б)|<a href="/x">жирно **a</a>|*<a href="/x">x</a>*
<strong><a href="https://site.ru/page">https://site.ru/page</a></strong> Звоните.|<em>Смотрите на <a href="https://site.ru/a_60*40*20_">https://site.ru/a_60*40*20_</a></em><b>!</b>
https://site.ru/a_60*40*20.jpg 5*6*7|<a href="/a)1/">x</a>5*6*7|Больше!<a href="/x">Подробнее</a>|https://site.ru/<a href="/x">x</a>""".replace("\n", "|").split("|")


def links(text):
    return re.findall(r'<a href="([^"]*)"', text)


def test_links_of_the_draft_lead_to_the_same_place():
    bare = "https://site.ru/a_60*40*20.jpg"
    raw = "<p>%s</p><p><strong><a href='x'>https://site.ru/p</a></strong> %s <i><a href='/y'>%s</a></i>, <a href='/a)1/'>z</a></p>" % (LONG, bare, bare)
    want = ["https://client.example/x", bare, "/y", "/a)1/"]
    assert links(wt.rewrite(raw, wt.draft(raw, "https://client.example/")).after) == want
    typed = wt.rewrite(raw, LONG + "\n\n%s [%s](/y)" % (bare, bare)).after  # и набранные руками
    assert links(typed) == [bare, "/y"] and words(typed)[1].endswith(bare * 2)


def words(text):
    """Вид каждой строки и слова, которые видит посетитель. Адрес словами в новом тексте стал ссылкой: слова те же."""
    seen = []
    reader = HTMLParser(convert_charrefs=True)
    reader.handle_data = seen.append
    reader.feed(text)
    reader.close()
    return [b["kind"] for b in wt.outline(text)], "".join("".join(seen).split())


@pytest.mark.parametrize("tag", ["p", "li", "h3", "blockquote"])
def test_draft_without_changes_gives_the_same_words(tag):
    """«Взять прежний текст за основу» не меняет чисел и знаков: сотрудник такую порчу не заметит."""
    for sign in SIGNS:
        if tag == "h3":
            sign = sign.replace("<br>", " ")
        raw = "<p>%s</p>\n\n<%s>%s</%s>\n\n<p>%s</p>" % (LONG, tag, sign, tag, LONG)
        raw = raw.replace("<li>", "<ul><li>").replace("</li>", "</li></ul>")
        assert words(wt.rewrite(raw, wt.draft(raw, "https://client.example/")).after) == words(raw), sign


def test_draft_keeps_random_signs():
    rnd = random.Random(1892)
    bits = [*"*_~`[]()<>#+-=|:!\\&.0123 \n", "а", "б", "1. ", "**", "&amp;", "copy;", "https://a.example/x", "<br>", "<b>", "</b>"]
    for _ in range(4000):
        body = "".join({"<": "&lt;", ">": "&gt;"}.get(b, b) for b in (rnd.choice(bits) for _ in range(rnd.randint(1, 12))))
        raw = "<p>%s</p>\n\n<p>я%s</p>\n\n<p>%s</p>" % (LONG, body, LONG)
        try:
            new = wt.rewrite(raw, wt.draft(raw, "")).after
        except PageFileError as e:  # «[copy;» без пары это незакрытый шорткод: такую запись не трогаем
            assert e.code == "unclear_body" and wt._RICH.search(body), body
            continue
        assert words(new) == words(raw), body


def test_size_typed_by_hand_is_not_markup():
    after = wt.rewrite(P2, LONG + "\n\nСтол 60*40*20, *курсив*, `5*6*7`, 2 * 3.").after
    assert "Стол 60*40*20, <em>курсив</em>, <code>5*6*7</code>, 2 * 3." in after


def test_outline_shows_words_not_markup():
    raw = '<h2>Цена &amp; срок</h2><p>Кухня<br>за <b>день</b>, <a href="/x/">подробно</a></p>\n<ul><li><p>раз</p></li><li>два</li></ul>\n%s\n<blockquote><p>Да</p></blockquote>\n\n<!--more-->\n\nКонец' % VIDEO
    assert wt.outline(raw) == [
        {"kind": "h", "text": "Цена & срок"}, {"kind": "p", "text": "Кухня\nза день, [подробно](/x/)"},
        {"kind": "li", "text": "раз"}, {"kind": "li", "text": "два"}, {"kind": "insert", "text": "видео (www.youtube.com)", "n": 1},
        {"kind": "quote", "text": "Да"}, {"kind": "more", "text": "граница анонса"}, {"kind": "p", "text": "Конец"}]


def test_hidden_text_is_noticed():
    """Тема показывает не этот текст: правка не была бы видна."""
    assert wt.visible(P1 + P2, "<div><p>Наша компания давно делает кухни на заказ.</p></div>")
    assert not wt.visible(P1 + P2, "<p>Другая страница</p>") and not wt.visible(FORM, "<form></form>")


# ---------- плагин собирает то же самое ----------

RUN = r"""
define('ABSPATH', '/');
function add_action() {}
function add_filter() {}
function plugin_basename() { return 'x'; }
function register_deactivation_hook() {}
// Настоящую чистку проверяет стенд. Здесь: то, чего «Автору» нельзя, меняет текст
function wp_kses_post($t) { return preg_replace('~</?(script|iframe|form|input|style)\b[^>]*>|\son\w+=\S+~i', '', $t); }
$in = json_decode(stream_get_contents(STDIN), true);
require $argv[1];
$out = array();
foreach ($in as $c) {
    $out[] = isset($c['at']) ? echo_ai_connect_link_place($c['text'], $c['at']) : echo_ai_connect_text_build($c['parts'], $c['text']);
}
echo json_encode($out);
"""
needs_php = pytest.mark.skipif(shutil.which("php") is None, reason="нет php")


def plugin(cases):
    done = subprocess.run(["php", "-d", "display_errors=stderr", "-r", RUN, "--", str(PLUGIN)], capture_output=True, text=True,
                          timeout=60, check=False, input=json.dumps(cases))
    assert done.returncode == 0 and done.stderr == "", done.stderr[-500:]
    return json.loads(done.stdout)


@needs_php
def test_plugin_builds_the_same_text():
    rnd, cases, want = random.Random(1590), [], []
    pool = [*BITS, VIDEO, FORM, PHOTO, SCRIPT, P1, P2, "<!--more-->", "<p>https://youtu.be/1</p>", "https://youtu.be/2\n", "[3d-book id=1]", "<!--nextpage-->", "\n\n", "\n"]
    for _ in range(3000):
        raw = "".join(rnd.choice(pool) for _ in range(rnd.randint(1, 8)))
        try:
            n = len(wt.inserts(raw))
            marks = rnd.sample(range(1, n + 1), rnd.randint(0, n))
            new = wt.rewrite(raw, LONG + "".join("\n\nЕще абзац.\n\n{{вставка %d}}" % i for i in marks))
        except PageFileError:
            continue
        cases.append({"text": raw, "parts": new.parts})
        want.append(new.after)
        assert wt._must(new.after) == wt._must(raw)
    assert len(cases) > 500
    assert plugin(cases) == want


@needs_php
def test_plugin_takes_no_foreign_code_and_loses_none():
    at = len(OLD[:OLD.index(VIDEO)].encode())
    video = {"at": at, "len": len(VIDEO.encode())}
    rest = {"at": len(OLD[:OLD.index(FORM)].encode()), "len": len((FORM + "\n\n" + SCRIPT).encode())}
    script = OLD.encode().index(b"<script>")
    good = [{"text": "<p>Новый.</p>"}, video, rest]
    assert plugin([{"text": OLD, "parts": good}]) == ["<p>Новый.</p>" + VIDEO + FORM + "\n\n" + SCRIPT]
    bad = [
        [{"text": "<p>x</p><script>evil()</script>"}, video, rest], [{"text": "<p onclick=x>x</p>"}, video, rest],
        [{"text": "<p>x</p>"}, video], [{"text": "<p>x</p>"}, rest], [{"text": "<p>x</p>"}],  # вставка потеряна
        [*good, video], [*good, {"text": "[evil]"}],  # лишняя
        [{"text": "<p>x</p>"}, {"at": script + 8, "len": 5}, video, rest],  # кусок изнутри скрипта стал бы текстом
        [{"text": "<p>x</p>"}, {**video, "len": video["len"] - 1}, rest], [{"text": "<p>x</p>"}, {**video, "at": at + 1}, rest],
        [*good, {"at": -1, "len": 2}], [*good, {"at": 0, "len": 0}], [*good, {"at": 0, "len": 10**9}],
        [*good, {"at": "0", "len": 2}], [*good, {"at": 0}], [*good, {"text": ["x"]}], [*good, "x"], [*good, None], [], "x", None, {},
        [{"text": "x"}] * 501, [{"text": "<title>x"}, video, rest], [{"text": "<p>https://youtu.be/2</p>"}, video, rest],
    ]
    assert plugin([{"text": OLD, "parts": p} for p in bad]) == [None] * len(bad)


@needs_php
def test_plugin_counts_each_insert_by_itself():
    """Набор названий сходится, а вставка другая: чужая форма, чужое видео, один скрипт дважды вместо двух."""
    a, b = '<script src="calc.js"></script>', '<script src="metrika.js"></script>'
    cases = [{"text": a + b, "parts": [{"at": 0, "len": len(a)}, {"at": 0, "len": len(a)}]},
             {"text": '[form id="5"]', "parts": [{"text": '[form id="999"]'}]},
             {"text": '<video src="a.mp4"></video>', "parts": [{"text": '<video src="https://evil.example/a.mp4"></video>'}]},
             {"text": "<p>https://youtu.be/1</p>", "parts": [{"text": "<p>Без ролика.</p>"}]},
             # форма по частям и шорткод, который складывается на стыке кусков
             {"text": '<form action="/a"><input name="x"></form>', "parts": [{"at": 0, "len": 18}, {"text": "<p>x</p>"}, {"at": 18, "len": 23}]},
             {"text": "[raw_js]", "parts": [{"at": 0, "len": 8}, {"text": "["}, {"text": "raw_js]"}]}, {"text": "[raw_js]", "parts": [{"text": "["}, {"text": "raw_js]"}]},
             {"text": '[3d-flip-book id="1"]', "parts": [{"text": "<p>Без книги.</p>"}]}]
    pair = "[raw_js]" + "x" + "[/raw_js]"
    cases += [{"text": pair, "parts": [{"at": 0, "len": 8}, {"text": "evil"}, {"at": 9, "len": 9}]},  # свое между частями чужого
              {"text": pair, "parts": [{"at": 0, "len": 9}, {"at": 9, "len": 9}]},
              {"text": pair, "parts": [{"at": 9, "len": 9}, {"at": 0, "len": 9}]},
              {"text": "[raw_js]" + pair, "parts": [{"at": 0, "len": 8}, {"text": "evil"}, {"at": 8, "len": 18}]}]  # и одиночный перед парой
    cases += [{"text": pair + "[raw_js]", "parts": [{"at": 18, "len": 8}, {"text": "evil"}, {"at": 0, "len": 18}]},  # и переставленный
              {"text": '<script>s = "[/raw_js]";</script>' + pair,
               "parts": [{"at": 0, "len": 33}, {"at": 33, "len": 8}, {"text": "evil"}, {"at": 42, "len": 9}]}]
    twice = [{"at": 18, "len": 18}, {"text": "<p>Свой.</p>"}, {"at": 0, "len": 18}]
    assert plugin([{"text": pair + pair.replace("x", "y"), "parts": twice}]) == [pair.replace("x", "y") + "<p>Свой.</p>" + pair]
    code, tail = "[form id=1]", '<script>s = "[/b]";</script>'  # похоже на конец шорткода, а начала нет: это не пара
    assert plugin([{"text": code + tail, "parts": [{"at": 0, "len": 11}, {"at": 11, "len": len(tail)}]}]) == [code + tail]
    good = {"text": a + b, "parts": [{"at": len(a), "len": len(b)}, {"at": 0, "len": len(a)}]}  # другой порядок можно
    assert plugin([*cases, good]) == [None] * len(cases) + [b + a]


@needs_php
def test_borders_are_open_by_the_same_rule():
    rnd, cases, want = random.Random(4), [], []
    pool = [*BITS, VIDEO, FORM, SCRIPT, "<pre>x", "<a href='x>y'>", "</a>", "<!-- x", "[box a='", "]", "<", "<form>", "</form>"]
    for _ in range(2000):
        raw = "".join(rnd.choice(pool) for _ in range(rnd.randint(1, 6)))
        at = rnd.randint(0, len(raw))
        cases.append({"text": raw, "at": len(raw[:at].encode())})
        want.append(wt.open_place(raw, at))
    got = plugin(cases)
    assert [c for c, a, b in zip(cases, got, want, strict=True) if a != b] == [] and 300 < sum(want) < 1700


