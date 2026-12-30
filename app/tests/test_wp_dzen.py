"""Лента для Дзена в плагине Echo AI Connect (dzen.php, Issue #1928): какие записи берет и что остается от текста.
Функции WordPress подставные, код плагина настоящий; на настоящем WordPress то же проверяет
test_wp_stand_setup_live.py."""
import json
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

import echo_api
from echo_api import dzen_feed
from echo_api.publishing import page_call

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="нет php")
PLUGIN = Path(echo_api.__file__).parent / "assets/wp-plugin/echo-ai-connect/dzen.php"
WORDPRESS = r"""
define('ABSPATH', '/');
$in = json_decode(stream_get_contents(STDIN), true);
class WP_Post {
    public $ID; public $post_title; public $post_excerpt; public $post_content; public $thumb;
    function __construct($v) { foreach ($v as $k => $x) $this->$k = $x; }
}
function add_action() {}
function echo_ai_connect_marked() { return array_map(fn($id) => (object) array('ID' => $id), $GLOBALS['in']['ours']); }
function wp_list_pluck($list, $key) { return array_map(fn($x) => $x->$key, $list); }
function get_option($key) { return $GLOBALS['in'][$key]; }
function get_posts($query) { fwrite(STDERR, json_encode($query));
    return array_map(fn($v) => new WP_Post($v), $GLOBALS['in']['posts']); }
function get_permalink($p) { return "https://kuhni.ru/s-$p->ID/"; }
function get_post_time() { return 1798545600; }
function home_url($path = '') { return 'https://kuhni.ru' . $path; }
function plugins_url($file) { return "https://kuhni.ru/plugin/$file"; }
function get_post_thumbnail_id($p) { return $p->thumb ? $p->ID : 0; }
function get_post_mime_type($id) { return $GLOBALS['in']['posts'][0]['thumb'][0]; }
function wp_get_attachment_image_src() { $t = $GLOBALS['in']['posts'][0]['thumb'];
    return array('https://kuhni.ru/cover', $t[1], 700); }
function wp_parse_url($url, $part) { return parse_url($url, $part); }
function url_to_postid($url) { return strpos($url, '/statya/') ? 5 : (strpos($url, '/uslugi/') ? 6 : 0); }
function get_post_type($id) { return $id === 5 ? 'post' : 'page'; }
function wp_specialchars_decode($s) { return htmlspecialchars_decode($s, ENT_QUOTES); }
function wp_check_invalid_utf8($s) { return preg_match('//u', $s) ? $s : ''; }
function wp_strip_all_tags($s) { return trim(strip_tags($s)); }
function strip_shortcodes($s) { return $s; }
function untrailingslashit($s) { return rtrim($s, '/'); }
function has_blocks($s) { return strpos($s, '<!-- wp:') !== false; }
function wpautop($s) {
    return implode('', array_map(fn($x) => $x === '' || $x[0] === '<' ? $x : "<p>$x</p>", explode("\n\n", $s))); }
function esc_html($s) { return htmlspecialchars($s, ENT_QUOTES); }
function esc_url($s) { return htmlspecialchars($s, ENT_QUOTES); }
function wp_kses($s, $allowed) {
    return preg_replace('~ (?!href=|src=)[a-z]+="[^"]*"~', '', strip_tags($s, array_keys($allowed))); }
"""


def run(code, **given):
    data = {"ours": [7], "blog_public": "1", "blogname": "Кухни Ромашка", "posts": [], **given}
    out = subprocess.run(["php", "-r", WORDPRESS + f"require {json.dumps(str(PLUGIN))};" + code], capture_output=True,
                         input=json.dumps(data), text=True, timeout=30, check=False)
    assert out.returncode == 0 and "Warning" not in out.stdout and "Fatal" not in out.stdout, out.stdout + out.stderr
    return out


def post(**kw):
    return {"ID": 24, "post_title": "Фасады", "post_excerpt": "Кратко", "post_content": "<p>Текст.</p>",
            "thumb": None, **kw}


def text(html, name="Кухни Ромашка"):
    out = run("echo echo_ai_connect_dzen_html($in['html']);", html=html, blogname=name)
    return out.stdout.replace("\n", "")


def test_only_published_posts_of_our_users_are_asked():
    out = run("echo echo_ai_connect_dzen_feed();", posts=[post()])
    query = json.loads(out.stderr)
    assert {k: query[k] for k in ("post_type", "post_status", "has_password", "author__in", "numberposts")} == {
        "post_type": "post", "post_status": "publish", "has_password": False, "author__in": [7], "numberposts": 50}
    at = datetime(2026, 12, 30, tzinfo=UTC)
    assert dzen_feed.read(out.stdout, "kuhni.ru", at) == {"state": "ok", "items": 1, "recent": 1, "bad": 0}
    assert "<category>noindex</category>" in out.stdout and "utm_source=dzen&amp;" in out.stdout


@pytest.mark.parametrize("given", [{"ours": []}, {"blog_public": "0"}, {"posts": []}])
def test_no_feed_without_our_user_posts_or_open_site(given):
    out = run("echo echo_ai_connect_dzen_feed();", **{"posts": [post()], **given})
    assert out.stdout == "" and ("ours" not in given or out.stderr == "")  # без автора WordPress отдал бы записи всех


@pytest.mark.parametrize(("thumb", "image"), [
    (None, "https://kuhni.ru/plugin/dzen-1.png"), (["image/jpeg", 700], "https://kuhni.ru/cover"),
    (["image/jpeg", 699], "https://kuhni.ru/plugin/dzen-1.png"), (["image/webp", 1200], "https://kuhni.ru/plugin/dzen-1.png"),
])
def test_every_post_has_a_wide_picture(thumb, image):
    assert f'<enclosure url="{image}"' in run("echo echo_ai_connect_dzen_feed();", posts=[post(thumb=thumb)]).stdout


def test_broken_signs_do_not_close_the_feed():
    bad = post(post_title="A \x07& <b>Б</b>", post_content="<p>Конец ]]> тут \x0b.</p>")
    out = run("echo echo_ai_connect_dzen_feed();", posts=[bad], blogname="Дом &amp; <Сад>").stdout
    assert dzen_feed.read(out, "kuhni.ru", datetime(2026, 12, 30, tzinfo=UTC))["items"] == 1
    assert "<title>A &amp; Б</title>" in out and "<title>Блог Дом &amp; &lt;Сад&gt;</title>" in out


@pytest.mark.parametrize(("html", "expected"), [
    ("<p>Польза. Закажите замер в «Кухнях Ромашке». Дальше.</p>", "<p>Польза. Дальше.</p>"),
    ("<p>Позвоните нам.</p>", ""), ("<p>Купите кухню у нас со скидкой 20%.</p>", ""),
    ("<p>Мы дарим скидку 10%.</p>", ""), ("<p>Запишитесь по телефону +7 (900) 000-00-00.</p>", ""),
    ("<p>Скидка для наших гостей.</p>", ""), ("<p>Забронируйте замер: 8-900-000-00-00.</p>", ""),
    ("<p>Нашли скидку? Проверьте срок.</p>", "<p>Нашли скидку? Проверьте срок.</p>"),
    ("<p>Нашёл скидку? Приёмы.</p>", "<p>Нашёл скидку? Приёмы.</p>"), ("<p>Запишитесь: 8 900 000–00–00.</p>", ""),
    ("<p>Выбирайте дом за 7 500 000 - 8 500 000 рублей.</p>",
     "<p>Выбирайте дом за 7 500 000 - 8 500 000 рублей.</p>"),
    ("<p>Выбирайте дом до 8 000 000 рублей.</p>", "<p>Выбирайте дом до 8 000 000 рублей.</p>"),
    ("<p>Мы советуем: начните с замера.</p>", "<p>Мы советуем: начните с замера.</p>"),
    ('<p>Оставьте заявку <a href="https://kuhni.ru/uslugi/">тут</a>.</p>', ""),
    ('<p>Оставьте заявку <a href="https://www.kuhni.ru/">тут</a>.</p>', ""),
    ('<p>Начните с <a href="/statya/">замера</a>.</p>', '<p>Начните с <a href="https://kuhni.ru/statya/">замера</a>.</p>'),
    ("<p>Закажите замер у двух компаний.</p>", "<p>Закажите замер у двух компаний.</p>"),
    ("<p>Польза. Запросите замер в «Кухнях Ромашке».</p>", "<p>Польза.</p>"),
    ("<p>Запросите смету у двух компаний.</p>", "<p>Запросите смету у двух компаний.</p>"),
    ("<p>Кухни Ромашка делает фасады.</p>", "<p>Кухни Ромашка делает фасады.</p>"),
    ("<h2>Заявка</h2><p>Напишите нам.</p><h2>Шаги</h2><ul><li>Раз</li></ul>", "<h2>Шаги</h2><ul><li>Раз</li></ul>"),
    ("<h5>Мелкий</h5><p><em>а</em> <del>б</del><br>в</p>", "<h4>Мелкий</h4><p><i>а</i> <s>б</s> в</p>"),
    ("<table><tr><th>Вид</th><th>Цена</th></tr><tr><td>МДФ</td><td>100</td></tr></table><p>к</p>",
     "<ul><li><b>МДФ</b>: 100</li></ul><p>к</p>"),
    ('<p style="text-align:center">Начало.</p>\n\nПольза.\n\nЕще.\n\nПозвоните&nbsp;нам.',
     "<p>Начало.</p><p>Польза.</p><p>Еще.</p>"),
    ("<!-- wp:list --><ul><li>Раз<ul><li>Два</li></ul></li><li>Позвоните нам<ul><li>Три</li></ul></li></ul>",
     "<ul><li>Раз<ul><li>Два</li></ul></li><li><ul><li>Три</li></ul></li></ul>"),
    ("<!-- wp:code --><pre><code>раз\n\nдва\n</code></pre>", "<blockquote><p>раз</p><p>два</p></blockquote>"),
    ("<blockquote>Позвоните нам.</blockquote><p>к</p>", "<p>к</p>"),
    ('<!-- wp:buttons --><div><a href="/uslugi/">Оставьте заявку</a></div><p>к</p>', "<p>к</p>"),
    ("<p>Польза. <strong>Позвоните нам. Мы ждем.</strong></p><p>к</p>", "<p>к</p>"),
    ("<p>Позвоните нам. Они ответят.</p><p>к</p>", "<p>к</p>"),
    ("<ul><li>Позвоните нам.</li></ul><p>к</p>", "<p>к</p>"),
    ('<p>Начните с <a href="/blog/zamer/">замера</a>.</p>', '<p>Начните с <a href="https://kuhni.ru/blog/zamer/">замера</a>.</p>'),
    ('<p><img class="a" src="/a.png" alt="x"></p>', '<figure><img src="https://kuhni.ru/a.png"></figure>'),
    ("<figure><div>https://video.example/1</div></figure><p>к</p>", "<p>к</p>"),
    ("<h2><strong>Шаг</strong></h2><p>к</p><script>alert(1)</script>", "<h2>Шаг</h2><p>к</p>"),
    ("<figure><table><tr><th>В</th><th>Да</th><th>Дата</th></tr><tr><td>Можно?</td><td>да</td><td></td></tr></table></figure>",
     "<ul><li><b>Можно?</b> да</li></ul><p>Заполните сами: Дата.</p>"),
    ("<table><tr><td>Замер</td><td>Позвоните нам</td></tr><tr><td>а</td><td>б</td></tr></table>",
     "<ul><li><b>а</b>: б</li></ul>"),
    ("<p>" + "слово " * 9000 + "</p>", "<p>" + ("слово " * 9000).strip() + "</p>"),
    ("<table><tr><td>а</td><td>б</td></tr></table><p>к</p>", "<ul><li><b>а</b>: б</li></ul><p>к</p>"),
])
def test_text_for_dzen(html, expected):
    assert text(html) == expected


def test_plugin_and_site_know_the_same_calls():
    """Слова призыва лежат в двух файлах: на echo-ai.tech новое слово дописали бы, а у клиентов на WordPress забыли."""
    site = (Path(__file__).parents[2] / "site/lib/dzen.mjs").read_text(encoding="utf-8")
    here = re.search(r"const CALL = /(.+)/i;", site)[1]
    assert re.search(r"const ECHO_AI_CONNECT_CALL = '~(.+)~iu';", PLUGIN.read_text(encoding="utf-8"))[1] == here


@pytest.mark.parametrize(("name", "html", "kept"), [
    ("Мария", "<p>Закажите до 5 марта.</p>", True), ("Тёплый Дом", "<p>Закажите замер в Тёплом Доме.</p>", False),
    ("H&amp;M", "<p>Закажите замер у H&amp;M.</p>", False), ("ИП Я", "<p>Закажите шкаф у мастера.</p>", True),
])
def test_name_of_the_site(name, html, kept):
    assert (text(html, name) != "") is kept


TAG = '<meta name="zen-verification" content="%s">'


@pytest.mark.parametrize(("raw", "line"), [
    ('<meta name="zen-verification" content="AbC123=" />', TAG % "AbC123="), (TAG % "abcdef" + "\n", TAG % "abcdef"),
    ("<META CONTENT='a:bcdef' NAME='zen-verification'>", TAG % "a:bcdef"),
    (TAG % "short", ""), ("abcdef123", ""), (["x"], ""), (False, ""),
    (TAG % "abcdef" + "<script>alert(1)</script>", ""),
    ('<meta name="robots" content="noindex">', ""), ('<meta name="yandex-verification" content="abcdef">', ""),
    ('<meta http-equiv="refresh" content="0;url=//evil.example">', ""), (TAG % "a&quot;><b>bcd", ""),
    ('<meta name="zen-verification" content="abcdef" onload="x()">', ""),
    ("<meta name='zen-verification' content='abcdef\">", ""),
    ('<meta name="zen-verification" name="zen-verification">', ""),
])
def test_only_the_dzen_confirmation_tag_is_shown(raw, line):
    assert run("echo echo_ai_connect_dzen_line();", echo_ai_connect_dzen_tag=raw).stdout == line


# ---------- подписи сайта и Дзена (page_call.py) ----------


def test_signature_of_the_site_stays_on_the_site_and_dzen_has_its_own():
    body = "<p>Текст.</p>" + page_call.for_wordpress("Закажите замер на kuhni.ru", 'Советы & "ответы" на kuhni.ru/a_b.')
    got = run("echo echo_ai_connect_dzen_feed();", posts=[post(post_content=body)]).stdout
    assert "Закажите" not in got and "echo-" not in got.split("<content:encoded>")[1]
    signed = re.search(r"<p>Советы.*?</p>", got)[0]
    assert '<a href="https://kuhni.ru/a_b">kuhni.ru/a_b</a>.' in signed and "&amp;" in signed
    assert got.index("Текст.") < got.index("Советы") < got.index("Источник")


@pytest.mark.parametrize("said", ['Подробнее (kuhni.ru/a)', 'На "kuhni.ru/a" & рядом', "Https://kuhni.ru/A",
                                  "kuhni.ru:8080/a.", "kuhni.ru?a=1&b=2", "Раз -- два kuhni.ru/a--b", "Просто слова"])
def test_plugin_and_server_find_the_same_links(said):
    body = "<p>Т.</p>" + page_call.for_wordpress("", said)
    got = run("echo echo_ai_connect_dzen_feed();", posts=[post(post_content=body)]).stdout
    links = re.findall(r'<a href="([^"]*)">', got.split("Источник")[0])
    want = re.findall(r'<a href="([^"]*)">', page_call.as_html(said.replace("a--b", "a-%2Db")))
    assert [x.replace("&#038;", "&amp;") for x in links] == want and "&amp;quot" not in got


@pytest.mark.parametrize("note", ["", "<!-- echo-dzen:  -->", "<!-- echo-dzen: <script>x</script> -->"])
def test_post_without_a_signature_and_odd_comment(note):
    got = run("echo echo_ai_connect_dzen_feed();", posts=[post(post_content="<p>Текст.</p>\n" + note)]).stdout
    assert "Текст." in got and "<script" not in got


def test_offer_is_not_in_the_feed():
    """Страница услуги или отрасли: на сайте целиком, в ленте ее нет, соседняя статья есть."""
    offer = page_call.off_feed("<p>Кухня от 90 000 руб.</p>") + page_call.for_wordpress("Закажите замер", "")
    found = run("echo echo_ai_connect_dzen_feed();", posts=[post(ID=1, post_content=offer), post(ID=2)]).stdout
    assert "s-2/" in found and "s-1/" not in found and "90 000" not in found
    assert run("echo echo_ai_connect_dzen_feed();", posts=[post(ID=1, post_content=offer)]).stdout == ""


def test_signature_only_for_the_site_does_not_empty_the_article():
    assert text("<p>Раз.</p>" + page_call.for_wordpress("Закажите замер", "")) == "<p>Раз.</p>"


def test_classic_editor_keeps_paragraphs_next_to_the_signature():
    got = text("Раз.\n\nДва." + page_call.for_wordpress("Закажите замер", "Советы"))
    assert got == "<p>Раз.</p><p>Два.</p>"
