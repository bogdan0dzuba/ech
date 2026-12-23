"""Форма настроек плагина Echo AI Connect (Issue #1206, раунд 14, пункт 9): открытая раньше форма не стирает то, что
плагин тем временем получил от Echo AI. Функции WordPress подставные, код плагина настоящий; на настоящем WordPress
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
$in = json_decode(stream_get_contents(STDIN), true);
$GLOBALS['db'] = $in['db'];
$_POST = $in['post'];
function add_action() {}
function add_filter() {}
function plugin_basename($f) { return $f; }
function get_option($k, $d = false) { return isset($GLOBALS['db'][$k]) ? $GLOBALS['db'][$k] : $d; }
function update_option($k, $v) { $GLOBALS['db'][$k] = $v; }
function delete_option($k) { unset($GLOBALS['db'][$k]); }
function current_user_can() { return true; }
function user_can() { return true; }
function check_admin_referer() {}
function wp_nonce_field() {}
function submit_button() {}
function wp_unslash($v) { return $v; }
function absint($v) { return abs((int) $v); }
function esc_attr($v) { return htmlspecialchars($v, ENT_QUOTES); }
function esc_html($v) { return esc_attr($v); }
function wp_dropdown_users($a) { printf('<select name="%s" data-selected="%d"></select>', $a['name'], $a['selected']); }
require $argv[1];
ob_start();
echo_ai_connect_page();
$html = ob_get_clean();
echo json_encode(array('db' => (object) $GLOBALS['db'], 'html' => $html));
"""


def page(values, user=0, post=None):
    """Открыть (post=None) или отправить форму, когда в базе values и user. Возвращает (значения, пользователь, html)."""
    db = {"echo_ai_connect": values, "echo_ai_connect_user": user}
    out = subprocess.run(["php", "-d", "display_errors=stderr", "-r", WORDPRESS, "--", str(PLUGIN)],
                         input=json.dumps({"db": db, "post": post or {}}), capture_output=True, text=True, timeout=30,
                         check=False)
    assert out.returncode == 0 and out.stderr == "", out.stderr
    got = json.loads(out.stdout)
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
