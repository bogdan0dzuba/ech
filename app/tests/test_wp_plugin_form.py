"""Плагин Echo AI Connect. Форма настроек (Issue #1206, раунд 14, пункт 9): открытая раньше форма не стирает то, что
плагин тем временем получил от Echo AI. Отметка «старые записи» (Issue #1590): по умолчанию
снята, право ровно одно, чужое, кроме опубликованных записей, остается закрытым.
Функции WordPress подставные, код плагина настоящий; на настоящем WordPress
то же проверяет test_wp_stand_setup_live.py."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import echo_api

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="нет php")
PLUGIN = Path(echo_api.__file__).parent / "assets/wp-plugin/echo-ai-connect/echo-ai-connect.php"
KEYS = ("metrika_id", "yandex_verification", "google_verification")
EMPTY = dict.fromkeys(KEYS, "")
OURS = {**EMPTY, "metrika_id": "555001", "yandex_verification": "abcdef0123456789"}
GOOGLE = "g" * 30
WORDPRESS = r"""
define('ABSPATH', '/');
$in = $GLOBALS["in"] = json_decode(stream_get_contents(STDIN), true);
$GLOBALS['db'] = $in['db'];
$_POST = $in['post'];
function add_action($name, $f) { $GLOBALS['hooks'][$name] = $f; }
function register_deactivation_hook($file, $f) { $GLOBALS['hooks']['off'] = $f; }
class WP_User {
    public $ID = 7;
    public $user_login = 'echo-ai';
    public $display_name;
    public $caps;
    public $roles;
    function __construct($caps) { $this->caps = $caps; $this->display_name = $GLOBALS['in']['name'] ?? 'Echo AI';
        $this->roles = array_filter(array_keys($caps), fn($c) => in_array($c, ['author', 'editor', 'subscriber'])); }
    function has_cap($c) { return !empty($this->caps[$c]); }
    function add_cap($c) { $this->caps[$c] = true; }
    function remove_cap($c) { unset($this->caps[$c]); }
}
class WP_Application_Passwords {
    static function get_user_application_passwords() { return array(); }
    static function create_new_application_password() { return $GLOBALS['refuse'] ? null : array('secret'); }
}
class Stop extends Exception {}
$GLOBALS['user'] = empty($in['caps']) ? null : new WP_User($in['caps']);
$GLOBALS['me'] = $in['me'] ?? 7;
$GLOBALS['refuse'] = !empty($in['refuse']);
$GLOBALS['role'] = new WP_User($in['role'] ?? array('publish_posts' => true));
$_GET = $in['get'] ?? array();
const HOUR_IN_SECONDS = 3600;
$GLOBALS['other'] = empty($in['other']) ? null : new WP_User($in['other']);
if ($GLOBALS['other']) { $GLOBALS['other']->ID = 8; }
function get_users() { return array_values(array_filter(array($GLOBALS['user'], $GLOBALS['other']))); }
$GLOBALS['meta'] = $in['meta'] ?? array();
function get_user_meta($id, $k = '') {
    return $k === 'echo_ai_connect_rewrite' ? $GLOBALS['meta'][$id] ?? '' : ($id === 7 ? '1' : ''); }
function update_user_meta($id, $k, $v) { $GLOBALS['meta'][$id] = $v; }
function delete_user_meta($id, $k) { unset($GLOBALS['meta'][$id]); }
function get_post_meta($id, $k) { return $GLOBALS['kept'][$id] ?? ''; }
function get_current_user_id() { return $GLOBALS['me'] ?? 7; }
function get_userdata($id) { return $id === 7 ? $GLOBALS['user'] : null; }
function get_role() { return $GLOBALS['role']; }
const ARRAY_A = 'ARRAY_A';
function get_post($p, $as = '') { $row = $GLOBALS['posts'][$p] ?? null;
    return $row && $as === '' ? (object) ($row + array('post_password' => '')) : $row; }
function wp_slash($v) { return addslashes($v); }
function wp_specialchars_decode($v) { return htmlspecialchars_decode($v, ENT_QUOTES); }
function sanitize_text_field($v) { return trim(strip_tags($v)); }
function wp_parse_url($u, $part) { return parse_url($u, $part); }
function home_url() { return 'https://site.example'; }
function username_exists() { return false; }
function is_wp_error($v) { return $v === null; }
$GLOBALS['made'] = array();
// косую черту снимает, как WordPress; отдает номер пользователя
function wp_update_user($d) {
    $GLOBALS['made'][] = array('display_name' => stripslashes($d['display_name'])) + $d; return 7;
}
function wp_insert_user($d) { wp_update_user($d); $GLOBALS['user'] = new WP_User(array('author' => true)); return 7; }
function get_comment($c) { return $c === 90 ? (object) array('comment_post_ID' => 2) : null; }
function is_multisite() { return false; }
function wp_is_application_passwords_available() { return true; }
function wp_is_application_passwords_available_for_user() { return true; }
function current_time($as, $gmt = 0) { return $gmt ? 'now gmt' : 'now'; }
function wp_date() { return 'now'; }
function wp_generate_password() { return 'x'; }
function admin_url($p) { return $p; }
function esc_url($u) { return $u; }
function site_url() { return 'https://site.example'; }
function nocache_headers() {}
function wp_die($text) { throw new Stop($text); }
function wp_redirect($to) { throw new Stop($to); }
function add_filter() {}
function plugin_basename($f) { return $f; }
function get_option($k, $d = false) { return isset($GLOBALS['db'][$k]) ? $GLOBALS['db'][$k] : $d; }
function update_option($k, $v) { $GLOBALS['db'][$k] = $v; }
function delete_option($k) { unset($GLOBALS['db'][$k]); }
function current_user_can() { return $GLOBALS['in']['can'] ?? true; }
function user_can() { return true; }
function check_admin_referer() {}
function wp_nonce_field() {}
function submit_button($text) { echo $text; }
function wp_unslash($v) { return isset($GLOBALS['posts']) ? stripslashes($v) : $v; }
function absint($v) { return abs((int) $v); }
function esc_attr($v) { return htmlspecialchars($v, ENT_QUOTES); }
function esc_html($v) { return esc_attr($v); }
function is_singular($type) { return $type === 'post' && !empty($GLOBALS['in']['single']); }
function get_queried_object() { return (object) $GLOBALS['in']['single']; }
function wp_strip_all_tags($v) { return strip_tags($v); }
function in_the_loop() { return $GLOBALS['in']['loop'] ?? true; }
function is_main_query() { return true; }
function get_the_ID() { return $GLOBALS['in']['now'] ?? 5; }
function get_queried_object_id() { return 5; }
function get_the_author_meta($field) { return $GLOBALS['in'][$field] ?? $field; }
function get_the_title($post) { return $post->post_title ?? 'Кухня'; }
function get_permalink() { return $GLOBALS['in']['link'] ?? 'https://site.example/kuhnya/'; }
function get_post_datetime($post, $field) {
    return empty($post->dates) ? false : new DateTimeImmutable($post->dates[$field]); }
function get_the_post_thumbnail_url($post) { return $post->image ?? false; }
function wp_json_encode($v, $flags) { return json_encode($v, $flags); }
function wp_dropdown_users($a) { printf('<select name="%s" data-selected="%d"></select>', $a['name'], $a['selected']); }
require $argv[1];
$out = array();
ob_start();
if (isset($in['posts'])) {
    $GLOBALS['posts'] = $in['posts'];
    foreach ($in['ask'] as $ask) {
        $caps = echo_ai_connect_narrow(array('base'), $ask[0], $ask[2] ?? 7, array_slice($ask, 1, 1));
        $out[] = $caps === array('base');
    }
} elseif (isset($in['save'])) {
    $GLOBALS['posts'] = $in['was'];
    if (isset($in['ready'])) { echo_ai_connect_ready(2, $in['ready'][0], $in['ready'][1]); } // текст собрал сам плагин
    $out = array(echo_ai_connect_keep($in['save'], $in['sent'], $in['raw'] ?? array()),
        echo_ai_connect_no_trash($in['empty'] ?? false, $in['sent']));
} elseif (isset($in['page'])) {
    $page = str_replace('{place}', ECHO_AI_CONNECT_PLACE, $in['page']);
    $out = echo_ai_connect_describe($page, 'О &quot;статье&quot;', true);
} elseif (isset($in['marked'])) {
    $page = str_replace(array('{place}', '{end}'), array(ECHO_AI_CONNECT_PLACE, ECHO_AI_CONNECT_ARTICLE),
        $in['marked']);
    $out = echo_ai_connect_markup($page, '{"ours":1}', $in['whole'] ?? true);
} elseif (isset($in['content'])) {
    $out = echo_ai_connect_article_place($in['content']);
} elseif (isset($in['single'])) {
    $GLOBALS['hooks']['template_redirect']();
    echo '<head>';
    $ours = $GLOBALS['hooks']['wp_head'] === 'echo_ai_connect_place';
    foreach ($in['head'] as $part) { // wp_head: место, где тема зовет wp_head(); flush: отдает готовый кусок
        if ($part === 'flush' && $ours) { ob_flush(); }
        elseif ($part === 'end' && $ours) { ob_end_flush(); }
        elseif ($part === 'wp_head') { if ($ours) { echo_ai_connect_place(); } }
        elseif (!in_array($part, array('flush', 'end'), true)) { echo $part; }
    }
    echo '</head>';
    if ($ours) { $GLOBALS['hooks']['shutdown'](); }
} elseif (isset($in['hook'])) {
    try { $GLOBALS['hooks'][$in['hook']](); } catch (Stop $e) { $out = $e->getMessage(); }
} else {
    echo_ai_connect_page();
}
$html = ob_get_clean();
echo json_encode(array('db' => (object) $GLOBALS['db'], 'html' => $html, 'out' => $out,
    'caps' => $GLOBALS['user'] ? $GLOBALS['user']->caps : null,
    'meta' => (object) $GLOBALS['meta'], 'made' => $GLOBALS['made'],
    'other' => $GLOBALS['other'] ? $GLOBALS['other']->caps : null));
"""


def php(**data):
    """Плагин на подставном WordPress: что осталось в базе, что показано, какие права у пользователя «Echo AI»."""
    out = subprocess.run(["php", "-d", "display_errors=stderr", "-r", WORDPRESS, "--", str(PLUGIN)],
                         input=json.dumps({"db": {}, "post": {}, **data}), capture_output=True, text=True, timeout=30,
                         check=False)
    assert out.returncode == 0 and out.stderr == "", out.stderr
    return json.loads(out.stdout)


def page(values, user=0, post=None):
    """Открыть (post=None) или отправить форму, когда в базе values и user: (значения, пользователь, html)."""
    got = php(db={"echo_ai_connect": values, "echo_ai_connect_user": user}, post=post or {})
    return got["db"].get("echo_ai_connect", EMPTY), got["db"].get("echo_ai_connect_user", 0), got["html"]


def opened(values, user=0):
    """Поля, которые отправит браузер, если форму открыть сейчас и ничего не менять."""
    html = page(values, user)[2]
    fields = {}
    for tag in re.findall(r"<input[^>]*>", html):
        attr = dict(re.findall(r'(\w+)="([^"]*)"', tag))
        fields[attr["name"]] = attr["value"]
    fields["echo_ai_user"] = re.search(r'data-selected="(\d+)"', html)[1]
    return {**fields, "echo_ai_connect_nonce": "x"}


def test_old_form_changes_only_what_the_person_changed():
    form = {**opened(EMPTY), "google_verification": GOOGLE}
    values, user, html = page(OURS, 7, form)
    assert values == {**OURS, "google_verification": GOOGLE} and user == 7
    assert "Сохранено." in html and 'value="555001"' in html


def test_both_changed_the_same_field_nothing_is_saved():
    form = {**opened(EMPTY), "metrika_id": "777777", "google_verification": GOOGLE}
    values, _, html = page(OURS, 0, form)
    assert values == OURS and "Не сохранено: пока страница была открыта" in html
    assert 'name="was_metrika_id" value="555001"' in html  # повтор идет уже от того, что записано
    values, user, html = page(OURS, 7, {**opened(OURS, 5), "echo_ai_user": "6"})
    assert (values, user) == (OURS, 7) and "Не сохранено" in html


def test_same_value_from_both_is_not_a_conflict():
    values, _, html = page(OURS, 0, {**opened(EMPTY), "metrika_id": "555001"})
    assert values == OURS and "Сохранено." in html


def test_person_can_change_and_clear_what_the_form_shows():
    form = {**opened(OURS, 5), "metrika_id": "777777", "yandex_verification": "", "echo_ai_user": "0"}
    assert page(OURS, 5, form)[:2] == ({**EMPTY, "metrika_id": "777777"}, 0)
    assert page(OURS, 5, {**opened(OURS, 5), "echo_ai_user": "6"})[:2] == (OURS, 6)


@pytest.mark.parametrize("lost", ["was_metrika_id", "was_yandex_verification", "was_google_verification"])
def test_form_that_does_not_say_what_it_showed_is_not_saved(lost):
    form = {**opened(OURS), "google_verification": GOOGLE}  # форма прежней версии плагина
    del form[lost]
    values, _, html = page(OURS, 0, form)
    assert values == OURS and "Не сохранено: пока страница была открыта" in html


def test_code_with_a_tag_is_refused_as_before():
    values, _, html = page(OURS, 0, {**opened(OURS), "google_verification": "<meta>"})
    assert values == OURS and "только значение content" in html


def test_version_is_the_same_everywhere():
    text = PLUGIN.read_text()
    version = re.search(r"\* Version: (\S+)", text)[1]
    assert set(re.findall(r"'version' => '([^']+)'", text)) == {version}
    assert "Stable tag: %s\n" % version in PLUGIN.with_name("readme.txt").read_text()


# ---------- описание для поиска у записи Echo AI (Issue #1206, замечание 59) ----------

def bare(page_):
    """Страница без разметки статьи: о ней отдельные тесты ниже."""
    return re.sub(r'<script type="application/ld\+json">.*?</script>\n?', "", page_)


THEIRS = '<meta name="description" content="x">'
MINE = '<meta name="description" content="О &quot;статье&quot;" />'


@pytest.mark.parametrize("other", [
    '<meta name="description" content="Другое">', "<META content='a > b' NAME = 'Description'/>",
    "<meta name=description content=x>", '<meta\n  property="og:x"\n  name=" description ">',
])
def test_description_of_a_theme_or_plugin_is_never_doubled(other):
    for page_ in ("<head>{place}%s</head>", "<head>%s{place}</head>"):  # тема выводит его и до, и после wp_head
        assert php(page=page_ % other)["out"] == page_.replace("{place}", "") % other


@pytest.mark.parametrize("near", [
    "", '<meta property="og:description" content="x">', '<meta name="twitter:description" content="x">',
    '<meta name="description-old" content="x">', '<meta data-name="description" content="x">',
    '<meta name="keywords" content="name=description">', "<p>meta name=\"description\"</p>",
])
def test_description_is_added_once_when_there_is_no_other(near):
    page_ = "<head>{place}" + near + "</head><p>{place}</p>"  # такая же строка в тексте статьи остается текстом
    out = php(page=page_)["out"]
    assert out == "<head>" + MINE + near + "</head><p><!-- echo-ai-connect: description --></p>"


@pytest.mark.parametrize("post, says", [
    ({}, True), ({"post_author": 8}, False), ({"post_status": "private"}, False), ({"post_password": "x"}, False),
    ({"post_excerpt": " <b></b> "}, False),
])
def test_description_only_at_open_posts_of_our_user(post, says):
    post = {"post_status": "publish", "post_password": "", "post_author": "7",
            "post_excerpt": ' <b>О "кухне"</b> ', **post}
    line = '<meta name="description" content="О &quot;кухне&quot;" />' if says else ""
    assert bare(php(single=post, head=["wp_head"])["html"]).replace("\n", "") == "<head>" + line + "</head>"


@pytest.mark.parametrize("head", [
    ["wp_head", THEIRS], [THEIRS, "wp_head"], [THEIRS, "flush", "wp_head"], ["wp_head", "flush", THEIRS],
    ["wp_head", "end", THEIRS],
])
def test_theme_that_sends_the_page_in_parts_gets_no_second_description(head):
    post = {"post_status": "publish", "post_password": "", "post_author": "7", "post_excerpt": "Кухня"}
    html = bare(php(single=post, head=head)["html"])
    assert html.replace("\n", "") == "<head>" + THEIRS + "</head>"


def test_page_without_our_place_is_not_touched():
    assert php(page="<head></head>")["out"] == "<head></head>"


# ---------- разметка статьи для Метрики и поиска (Issue #2234) ----------

OUR_LD = '<script type="application/ld+json">{"ours":1}</script>'
OPEN = {"post_status": "publish", "post_password": "", "post_author": "7", "post_excerpt": "Кухня"}


def ld(single, **more):
    """Разметка, которую плагин поставил на страницу записи, или None."""
    html = php(single={**OPEN, **single}, head=["wp_head"], **more)["html"]
    found = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL)
    assert len(found) <= 1 and html.count("<script") == len(found)
    return json.loads(found[0]) if found else None


@pytest.mark.parametrize("other", [
    '<div itemscope itemtype="https://schema.org/Article">',
    "<article itemtype='http://schema.org/BlogPosting' itemscope>",
    "<main class=x itemtype=https://schema.org/NewsArticle>", '<div title="a > b" itemtype="https://schema.org/TechArticle">',
    '<script type="application/ld+json">{"@type": "schema:Article"}</script>',
    '<script type="application/ld+json">{"@type": "Article"}</script>',
    "<script class='seo' type='application/ld+json'>\n"
    "{\"@graph\":[{\"@type\" : [\"WebPage\", \"BlogPosting\"]}]}</script>",
    '<script type="application/ld+json">{"@type":"https:\\/\\/schema.org\\/NewsArticle"}</script>',
])
def test_article_markup_of_a_theme_or_plugin_is_never_doubled(other):
    for page_ in ("<head>{place}</head><p>Т</p>{end}%s", "<head>%s{place}</head><p>Т</p>{end}",
                  "<head>{place}</head>%s"):
        want = page_.replace("{end}", "").replace("{place}", "<!-- echo-ai-connect: description -->") % other
        assert php(marked=page_ % other)["out"] == want


@pytest.mark.parametrize("near", [
    "", '<script type="application/ld+json">{"@type":"Organization","name":"Article"}</script>',
    '<script type="application/ld+json">{"@type":"JobPosting"}</script>', '<div itemtype="https://schema.org/WebPage">',
    '<meta property="og:type" content="article">', '<code>{"@type": "BlogPosting"}</code>',
    '<p>itemtype="https://schema.org/Article"</p>', '<article class="Article">',
])
def test_article_markup_stands_right_after_the_text(near):
    """Границы статьи Метрика берет по блоку с разметкой: в начале страницы в них попали бы меню и подвал."""
    page_ = "<head>{place}</head>" + near + "<div><p>Т</p>{end}</div>"
    place = "<!-- echo-ai-connect: description -->"
    assert php(marked=page_)["out"] == page_.replace("{end}", OUR_LD).replace("{place}", place)
    assert php(marked=page_, whole=False)["out"] == page_.replace("{end}", "").replace("{place}", place)
    in_js = '<script>var post = {"html":"<p>Т<\\/p><!-- echo-ai-connect: \\"article\\/\\" -->"}</script>'
    assert php(marked=in_js + page_)["out"] == in_js + page_.replace("{end}", OUR_LD).replace("{place}", place)
    twice = php(marked=page_ + "{end}")["out"]
    assert twice == page_.replace("{end}", OUR_LD).replace("{place}", place)  # тема вывела текст дважды


def test_article_markup_goes_to_the_head_when_the_theme_shows_the_text_by_itself():
    place = "<!-- echo-ai-connect: description -->"
    assert php(marked="<head>{place}</head>")["out"] == "<head>" + OUR_LD + "\n" + place + "</head>"
    assert php(marked="<head>{place}</head>", whole=False)["out"] == "<head>" + place + "</head>"
    assert php(marked="<head></head>")["out"] == "<head></head>"


def test_only_the_text_of_this_very_post_gets_the_place():
    mark = '<p>Т</p>\n<!-- echo-ai-connect: "article/" -->'
    assert php(content="<p>Т</p>")["out"] == mark
    assert php(content="<p>Т</p>", now=6)["out"] == "<p>Т</p>"  # похожая статья под текстом
    assert php(content="<p>Т</p>", loop=False)["out"] == "<p>Т</p>"  # SEO-плагин собирает описание


def test_article_markup_names_the_article_its_dates_and_the_company():
    site = {"@type": "Organization", "name": "Кухни «Вега» & Ко", "url": "https://site.example"}
    db = {"blogname": "Кухни «Вега» &amp; Ко"}
    link = "https://site.example/kuhnya/"
    dates = {"date": "2026-12-30T10:00:00+03:00", "modified": "2027-01-02T12:30:00+03:00"}
    got = ld({"post_title": "Кухня &lt;5 м&gt; <i>за</i> &laquo;час&raquo; &lt;/script&gt;",
              "post_excerpt": 'О "кухне" </script>',
              "dates": dates, "image": "https://site.example/a.jpg"}, db=db)
    assert got == {"@context": "https://schema.org", "@type": "BlogPosting", "@id": link, "url": link,
                   "mainEntityOfPage": link, "headline": "Кухня <5 м> за «час» </script>", "author": site,
                   "publisher": site,
                   "description": 'О "кухне"', "datePublished": dates["date"], "dateModified": dates["modified"],
                   "image": "https://site.example/a.jpg"}
    plain = ld({"post_excerpt": ""}, db=db, display_name="Прежнее название")  # сайт переименовали после подключения
    assert plain["author"] == site and not {"description", "image", "datePublished", "dateModified"} & set(plain)
    title = "Кухни «Вега» & Ко"  # новое название вписали в «Ник», как советует плагин
    assert ld({}, db=db, display_name=title, nickname=title)["author"] == site
    anna = ld({}, db=db, display_name="Анна Петрова", nickname="Анна Петрова")  # имя вписал администратор
    assert anna["author"] == {"@type": "Person", "name": "Анна Петрова"} and anna["publisher"] == site


@pytest.mark.parametrize("post", [{"post_author": 8}, {"post_status": "private"}, {"post_password": "x"},
                                  {"post_title": " <b></b> "}])
def test_article_markup_only_at_open_posts_of_our_user(post):
    assert ld({}) is not None and ld(post) is None


# ---------- кого читатель видит автором (Issue #2075) ----------

@pytest.mark.parametrize("title, seen", [
    ("Кухни &quot;Вега&quot; &amp; Ко", 'Кухни "Вега" & Ко'), ("  ", "site.example"), ("О\\К", "О\\К"),
    ("я" * 300, "я" * 100), ("&lt;b&gt;&lt;/b&gt;", "site.example")])
def test_author_of_the_articles_is_the_company(title, seen):
    """Читатель видит компанию, администратор в списке пользователей «Echo AI»."""
    got = php(hook="admin_post_echo_ai_connect_allow", db={"blogname": title}, post={"echo_state": STATE})
    [user] = got["made"]
    assert user["display_name"] == seen
    assert (user["user_login"], user["first_name"], user["role"]) == ("echo-ai", "Echo AI", "author")
    assert "password=secret" in got["out"]


def test_former_name_is_changed_once_and_only_if_nobody_changed_it():
    named = {"blogname": "Кухни Вега", "echo_ai_connect_named": "1"}
    got = php(hook="admin_init", caps=AUTHOR, db={"blogname": "О\\К"})
    assert got["made"] == [{"ID": 7, "display_name": "О\\К", "first_name": "Echo AI"}]
    assert got["db"] == {**named, "blogname": "О\\К"}
    assert php(hook="admin_init", caps=AUTHOR, db=named)["made"] == []  # вернули «Echo AI» сами: больше не трогаем
    got = php(hook="admin_init", caps=AUTHOR, name="Анна, кухни Вега", db={"blogname": "Кухни Вега"})
    assert got["made"] == [] and got["db"] == named
    assert php(hook="admin_init", db={"blogname": "Кухни Вега"})["made"] == []  # нашего пользователя еще нет
    got = php(hook="admin_init", caps=AUTHOR, can=False, db={"blogname": "Кухни Вега"})  # зашел не администратор
    assert got["made"] == [] and "echo_ai_connect_named" not in got["db"]


def test_allow_window_says_whom_readers_will_see():
    ask = {"get": {"echo_state": STATE}, "db": {"blogname": "Вега &amp; Ко"}}
    assert "Автором статей читатели увидят: «Вега &amp; Ко»" in php(**ask)["html"]
    assert "Автором статей читатели увидят: «Анна»" in php(**ask, caps=AUTHOR, name="Анна")["html"]


# ---------- отметка «старые записи» (Issue #1590) ----------

AUTHOR, OLD = {"author": True}, {"author": True, "edit_others_posts": True, "echo_ai_connect_retire": True}
BOX = re.compile(r'<input type="checkbox" name="echo_old_posts" value="1" autocomplete="off"( checked)?>')
STATE = "s" * 60


def press(caps, **post):
    """Нажать «Разрешить»: права пользователя «Echo AI» после нажатия и ответ."""
    got = php(hook="admin_post_echo_ai_connect_allow", caps=caps, post={"echo_state": STATE, **post})
    return got["caps"], got["out"]


@pytest.mark.parametrize("caps", [None, AUTHOR, OLD])
def test_box_in_the_allow_window_is_never_ticked_for_the_person(caps):
    html = php(get={"echo_state": STATE}, caps=caps)["html"]
    assert [m[1] for m in BOX.finditer(html)] == [None]
    assert ("Сейчас старые записи открыты" in html) is (caps == OLD)
    assert "записи других авторов тоже, если вы не поставите отметку" in html


def test_only_the_tick_opens_old_posts_and_pressing_without_it_closes_them():
    caps, to = press(AUTHOR, echo_old_posts="1")
    assert caps == OLD and to.startswith("https://api.echo-ai.tech/api/connections/wordpress/callback?")
    assert press(AUTHOR)[0] == AUTHOR
    assert press(AUTHOR, echo_old_posts="on")[0] == AUTHOR
    caps, to = press(OLD)
    assert caps == AUTHOR and "password=secret" in to


def test_rewriting_needs_the_tick_set_when_it_already_spoke_of_a_new_text():
    """Отметку прежнего плагина ставили под другими словами: статью по ней не переписываем и не убираем."""
    before = {k: v for k, v in OLD.items() if k != "echo_ai_connect_retire"}
    nonce, hint = {"echo_ai_connect_old_nonce": "x"}, "нажмите «Сохранить отметку»"
    assert hint in php(caps=before, meta={"7": "1"})["html"] and hint not in php(caps=AUTHOR)["html"]
    assert hint not in php(caps=OLD, meta={"7": "1"})["html"]
    assert php(caps=before, post={**nonce, "echo_old_posts": "1"})["caps"] == OLD
    assert php(caps=before, post={**nonce, "echo_old_posts": "1"})["meta"] == {"7": "1"}
    assert php(hook="admin_post_echo_ai_connect_allow", caps=AUTHOR,
               post={"echo_state": STATE, "echo_old_posts": "1"})["meta"] == {"7": "1"}
    for closed in ({"post": nonce}, {"hook": "off"},
                   {"hook": "admin_post_echo_ai_connect_allow", "post": {"echo_state": STATE}}):
        assert php(caps=OLD, meta={"7": "1"}, **closed)["meta"] == {}


def test_refused_password_changes_no_rights():
    got = php(hook="admin_post_echo_ai_connect_allow", caps=AUTHOR, refuse=True,
              post={"echo_state": STATE, "echo_old_posts": "1"})
    assert got["caps"] == AUTHOR and "не дал создать доступ" in got["out"]


def test_connected_site_opens_and_closes_old_posts_on_the_settings_page():
    assert BOX.search(php(caps=AUTHOR)["html"])[1] is None and BOX.search(php(caps=OLD)["html"])[1] == " checked"
    assert not BOX.search(php()["html"])  # пользователя «Echo AI» нет: открывать нечего
    assert "Логин этого пользователя: echo-ai" in php(caps=AUTHOR)["html"]
    nonce = {"echo_ai_connect_old_nonce": "x"}
    got = php(caps=AUTHOR, post={**nonce, "echo_old_posts": "1"})
    assert got["caps"] == OLD and "может исправлять старые записи" in got["html"]
    got = php(caps=OLD, post=nonce)
    assert got["caps"] == AUTHOR and "старые записи для Echo AI закрыты" in got["html"]
    assert php(caps=OLD, post={"echo_ai_connect_nonce": "x"})["caps"] == OLD  # соседняя форма отметку не трогает


def test_widened_user_is_not_ours():
    """Право из отметки своего пользователя не прячет, любое другое лишнее право и другая роль прячут."""
    assert BOX.search(php(caps={"edit_others_posts": True, "author": True})["html"])[1] == " checked"
    for extra in ("manage_options", "unfiltered_html", "edit_users", "edit_pages", "install_plugins"):
        assert not BOX.search(php(caps={**OLD, extra: True})["html"]), extra
    assert not BOX.search(php(caps={"editor": True, "edit_others_posts": True})["html"])


@pytest.mark.parametrize("extra", ["subscriber", "edit_pages", "manage_options"])
def test_old_posts_can_be_closed_after_the_rights_of_our_user_were_changed(extra):
    """Своим мы его уже не считаем, но право у него осталось: закрыть его там, где обещает текст, можно всегда."""
    caps = {**OLD, extra: True}
    html = php(caps=caps)["html"]
    assert "Закрыть старые записи" in html and "все еще открыты" in html and not BOX.search(html)
    assert "Закрыть старые записи" not in php(caps={**AUTHOR, extra: True})["html"]
    assert "Сейчас старые записи открыты" in php(get={"echo_state": STATE}, caps=caps)["html"]
    for tick in ({}, {"echo_old_posts": "1"}):  # открыть такому пользователю отметкой нельзя
        got = php(caps=caps, post={"echo_ai_connect_old_nonce": "x", **tick})
        assert got["caps"] == {**AUTHOR, extra: True} and "старые записи для Echo AI закрыты" in got["html"]


def test_right_given_by_the_role_is_not_reported_as_closed():
    wide = {"publish_posts": True, "edit_others_posts": True}
    got = php(caps=OLD, role=wide, post={"echo_ai_connect_old_nonce": "x"})
    assert got["caps"] == AUTHOR and "все еще открыты: на сайте изменили роль" in got["html"]


def test_author_role_with_foreign_posts_is_an_obstacle():
    wide = {"publish_posts": True, "edit_others_posts": True}
    assert not BOX.search(php(caps=AUTHOR, role=wide)["html"])  # роль расширили позже: закрыть отметкой уже нельзя
    html = php(get={"echo_state": STATE}, role=wide)["html"]
    assert "Роль «Автор» на сайте изменена" in html and not BOX.search(html)


def test_switching_the_plugin_off_closes_old_posts():
    assert php(hook="off", caps=OLD)["caps"] == AUTHOR


POSTS = {
    1: {"post_type": "post", "post_status": "publish", "post_author": "7"},
    2: {"post_type": "post", "post_status": "publish", "post_author": "3"},
    3: {"post_type": "post", "post_status": "draft", "post_author": "3"},
    4: {"post_type": "page", "post_status": "publish", "post_author": "3"},
    5: {"post_type": "wp_block", "post_status": "publish", "post_author": "3"},
    6: {"post_type": "attachment", "post_status": "inherit", "post_author": "3"},
    7: {"post_type": "revision", "post_status": "inherit", "post_author": "3", "post_parent": 2},
    8: {"post_type": "revision", "post_status": "inherit", "post_author": "7", "post_parent": 3},
    9: {"post_type": "post", "post_status": "draft", "post_author": "7"},
    10: {"post_type": "post", "post_status": "private", "post_author": "3"},
    12: {"post_type": "post", "post_status": "publish", "post_author": "3", "post_password": "x"},
    11: {"post_type": "revision", "post_status": "inherit", "post_author": "3", "post_parent": 1},
}


def test_of_foreign_material_only_published_posts_are_open():
    asks = {(cap, item): False for cap in ("edit_post", "edit_page", "delete_post", "delete_page") for item in POSTS}
    asks.update({key: True for key in asks if key[1] in (1, 9)})  # свое: как у любого «Автора»
    asks.update({("edit_post", 2): True, ("edit_post", 11): True, ("delete_post", 11): True})
    asks.update({("edit_page", 11): True, ("delete_page", 11): True})
    asks.update({("edit_comment", 90): False, ("edit_post", 404): False})
    asks.update({(cap + "_post_meta", item): item == 1 for cap in ("add", "edit", "delete") for item in (1, 2)})
    got = php(caps=OLD, posts=POSTS, ask=[list(a) for a in asks])["out"]
    assert dict(zip(asks, got, strict=True)) == asks
    untouched = [["edit_posts", 3], ["read", 3], ["edit_post"], ["edit_post", 3, 8]]  # другие права и другие люди
    assert php(caps=OLD, posts=POSTS, ask=untouched)["out"] == [True] * 4


FOREIGN = {"post_author": "3", "post_type": "post", "post_status": "publish", "post_name": "staraya",
           "post_title": "Было",
           "post_password": "", "post_excerpt": "", "post_content": "текст", "guid": "it's"}
SENT = {**FOREIGN, "post_author": 7, "post_status": "trash", "post_name": "drugoe", "post_title": "Стало",
        "post_password": "x", "post_content": "новый", "post_excerpt": "описание", "guid": "g"}


def saved(caps, was, data=SENT, me=7):
    return php(caps=caps, save=data, sent={"ID": 2 if was else 0}, was={"2": was} if was else {}, me=me)["out"][0]


def refused(was, status, me=7, empty=False):
    sent = {"ID": 2 if was else 0, "post_status": status}
    return php(caps=OLD, save=SENT, sent=sent, was={"2": was} if was else {}, me=me, empty=empty)["out"][1]


def test_edit_of_a_foreign_post_changes_only_its_words():
    """Без этого чужую запись присваивают и удаляют или прячут сменой статуса."""
    kept = {**FOREIGN, "post_title": "Стало", "post_content": "новый", "post_excerpt": "описание", "guid": "it\\'s"}
    assert saved(OLD, FOREIGN) == kept
    assert saved(OLD, FOREIGN, {**SENT, "post_type": "page"}) == kept  # сменой вида записи защиту не обойти


def test_own_and_other_material_is_saved_as_sent():
    assert saved(OLD, {**FOREIGN, "post_author": "7"}, {**SENT, "post_author": 3}) == {**SENT, "post_author": 7}
    assert saved(OLD, None, {**SENT, "post_author": 3}) == {**SENT, "post_author": 7}
    assert saved(OLD, {**FOREIGN, "post_type": "log"}) == SENT and saved(
        OLD, None, {**SENT, "post_type": "log", "post_author": 3})["post_author"] == 3
    assert saved(OLD, FOREIGN, me=4) == SENT and saved(OLD, None, {**SENT, "post_author": 5}, me=3)["post_author"] == 5


def test_untouched_fields_survive_the_cleaning_of_wordpress():
    """WordPress чистит всю запись при любом сохранении: правка заголовка вырезала бы из текста ролик."""
    video = "<iframe src='x'></iframe> it's A & B"
    slashed = video.replace("'", "\\'")
    cleaned = {**SENT, "post_title": "Стало", "post_content": " A &amp; B"}
    for author in ("1", "7"):  # в нашу статью ролик мог вставить администратор сайта
        was = {**FOREIGN, "post_author": author, "post_content": video}

        def got(raw, was=was, me=7):
            return php(caps=OLD, save=cleaned, sent={"ID": 2}, was={"2": was}, me=me, raw=raw)["out"][0]

        assert got({"ID": 2, "post_title": "Стало", "post_content": slashed})["post_content"] == slashed
        assert got({"ID": 2, "post_title": "Стало", "post_content": slashed})["post_title"] == "Стало"
        # новый текст чистит WordPress: разметку, запрещенную роли, право не открывает
        assert got({"ID": 2, "post_content": slashed + "<script>"})["post_content"] == " A &amp; B"
        assert got({"ID": 0, "post_content": slashed})["post_content"] == " A &amp; B"
        assert got({"ID": 2, "post_content": slashed}, me=4)["post_content"] == " A &amp; B"
        # новая прежняя версия (revision) хранит тот же текст: по ней клиент возвращается назад
        version = {**cleaned, "post_type": "revision"}
        copy = php(caps=OLD, save=version, sent={}, was={"2": was}, raw={"post_parent": 2, "post_content": slashed})
        assert copy["out"][0]["post_content"] == slashed
        assert got({"post_parent": 2, "post_content": slashed})["post_content"] == " A &amp; B"  # это не версия
        page = {**was, "post_type": "page"}
        assert got({"ID": 2, "post_content": slashed}, was=page)["post_content"] == " A &amp; B"


def test_only_the_text_built_by_the_plugin_is_saved_without_cleaning():
    video = "<iframe src='x'></iframe>"
    slashed = video.replace("'", "\\'")

    def got(ready, me=7):
        return php(caps=OLD, save={**SENT, "post_content": "чистый"}, sent={"ID": 2}, was={"2": FOREIGN}, me=me,
                   raw={"ID": 2, "post_content": slashed}, ready=ready)["out"][0]["post_content"]

    assert got([video, None]) == slashed
    assert got([video + " ", None]) == got(None) == got([video, None], me=4) == "чистый"


def test_only_a_new_text_makes_the_post_updated():
    """Заголовок статью не обновляет: новую дату показали бы посетителю и поиску."""
    old, new = ({"post_modified": day, "post_modified_gmt": day + " gmt"} for day in ("2025", "2026"))
    was = {**FOREIGN, "post_status": "publish", "post_content": "Текст", "post_date": "2025", **old}

    def dates(raw, was=was, me=7, ready=None, **data):
        sent = {**SENT, "post_status": "publish", "post_content": raw["post_content"], "post_name": was["post_name"],
                "post_date": "2025", **new, **data}
        out = php(caps=OLD, save=sent, sent={"ID": 2}, was={"2": was}, me=me, raw=raw,
                  ready=ready)["out"][0]
        return {key: out[key] for key in new}

    same, other = {"ID": 2, "post_content": "Текст"}, {"ID": 2, "post_content": "Другой"}
    for author in ("1", "7"):  # чужая запись и своя
        assert dates(same, {**was, "post_author": author}) == old
        assert dates(other, {**was, "post_author": author}) == new
    # текст собрал сам плагин: наша ссылка и возврат прежнего текста дату не двигают, новый текст двигает
    before = {"post_modified": "2024", "post_modified_gmt": "2024 gmt"}
    for date, want in ((old, old), (before, before), (None, new)):
        assert dates(other, ready=["Другой", date]) == want and dates(other, ready=["Третий", date]) == new
    assert dates(same, me=4) == new  # правит сам клиент
    mine = {**was, "post_author": "7"}
    assert dates(same, {**mine, "post_status": "draft"}) == new and dates(same, mine, post_status="draft") == new
    assert dates(same, {**was, "post_type": "page"}) == new
    assert dates(same, mine, post_name="novyj") == new and dates(same, mine, post_date="2026") == new
    # версия для возврата датирована временем правки: WordPress взял бы дату записи, а она прежняя
    version = {**SENT, "post_type": "revision", "post_date": "2025", "post_date_gmt": "2025"}
    raw = {"post_parent": 2, "post_content": "Текст"}
    copy = php(caps=OLD, save=version, sent={}, was={"2": was}, raw=raw)["out"][0]
    assert [copy[k] for k in ("post_date", "post_modified")] == ["now"] * 2
    assert [copy[k] for k in ("post_date_gmt", "post_modified_gmt")] == ["now gmt"] * 2


def test_foreign_post_cannot_be_trashed_by_an_edit():
    assert refused(FOREIGN, "trash") is True
    assert refused(FOREIGN, "publish") is False and refused(FOREIGN, "publish", empty=True) is True
    assert refused({**FOREIGN, "post_author": "7"}, "trash") is False and refused(None, "trash") is False
    assert refused({**FOREIGN, "post_type": "log"}, "trash") is False and refused(FOREIGN, "trash", me=4) is False


def test_limits_do_not_depend_on_the_role_the_user_has_now():
    """Личное право переживает смену роли: администратор понизил «Echo AI», а чужие черновики открылись бы."""
    for caps in (OLD, AUTHOR, {**OLD, "editor": True}, {"edit_others_posts": True}, {**OLD, "edit_pages": True}):
        got = php(caps=caps, posts=POSTS, ask=[["edit_post", 3], ["delete_post", 2], ["edit_post", 2]])["out"]
        assert got == [False, False, True], caps
        assert saved(caps, FOREIGN)["post_status"] == "publish"


def test_other_users_of_the_plugin_lose_the_right():
    got = php(hook="admin_post_echo_ai_connect_allow", caps=AUTHOR, other=OLD,
              post={"echo_state": STATE, "echo_old_posts": "1"})
    assert got["caps"] == OLD and got["other"] == AUTHOR
