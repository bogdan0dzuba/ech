"""Плагин Echo AI Connect на настоящем тестовом WordPress (Issue #1207): установка архива из кабинета, права, вывод на
страницу, запись под ролью «Автор», отмена, удаление без следа.

Стенд и запуск как у test_wp_stand_live.py (docs/WP-STAND.md): без WP_STAND_LIVE=1 тесты пропускаются.
    WP_STAND_LIVE=1 DATABASE_URL=... ECHO_TESTS_ALLOW_TRUNCATE=1 pytest -q tests/test_wp_stand_setup_live.py
Яндекс поддельный (test_site_setup.SiteWorld), WordPress и база настоящие."""
import base64
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import httpx
import pytest
from sqlalchemy import select, update
from test_publisher import make_client, new_article, pub
from test_site_setup import ALL, UIN, SiteWorld, begin, codes, go, make, ops
from test_wp_stand_live import (  # noqa: F401
    LIVE,
    STAND,
    _ctx,
    connect_author,
    factory,
    live_requirements,
    pw,
    run_publisher,
)

from echo_api import counter_reading, dzen_feed, dzen_setup, improve_wp, page_improve, site_probe
from echo_api import site_edit as se
from echo_api import site_setup as ss
from echo_api import wp_credentials as wpc
from echo_api.models import (
    AppUser,
    Article,
    Client,
    Membership,
    PageImprove,
    PageWatch,
    PageWatchPage,
    Site,
    SiteEdit,
    now,
)
from echo_api.publishing import base, live_page, page_call, post_calls
from echo_api.publishing.wordpress import EditError, WordPressCredentials

pytestmark = pytest.mark.skipif(not LIVE, reason="нужен тестовый WordPress: WP_STAND_LIVE=1")
WWW = os.environ.get("WP_STAND_WWW", "/tmp/wpstand/www")
PLUGINS = WWW + "/wp-content/plugins"
FULL = {"metrika_id": "555001", "yandex_verification": UIN, "google_verification": ""}
EMPTY = {"metrika_id": "", "yandex_verification": "", "google_verification": ""}


def php(code):
    """Код внутри WordPress стенда: то, что администратор делает на странице плагина."""
    head = ("$_SERVER['HTTP_HOST']='127.0.0.1:8443';$_SERVER['HTTPS']='on';$_SERVER['REQUEST_URI']='/';"
            "define('WP_ADMIN',true);require '%s/wp-load.php';require_once ABSPATH.'wp-admin/includes/admin.php';"
            "wp_set_current_user(get_user_by('login','admin_test')->ID);" % WWW)
    out = subprocess.run(["php", "-r", head + code], capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0 and "Fatal" not in out.stdout + out.stderr, out.stderr[-500:]
    return out.stdout


def save_form(user="", was=None, **values):
    """Настоящая форма настроек плагина с проверкой nonce. was: что форма показывала, по умолчанию то, что записано."""
    shown = was or json.loads(php("echo wp_json_encode(echo_ai_connect_values()+array('echo_ai_user'=>"
                                  "(string)get_option('echo_ai_connect_user',0)));"))
    fields = {**EMPTY, **values, **{"was_" + k: v for k, v in shown.items()}}
    post = "".join("$_POST['%s']=wp_slash('%s');" % (k, v.replace("'", "\\'")) for k, v in fields.items())
    who = "get_user_by('login','%s')->ID" % user if user else "0"
    return php("%s$_POST['echo_ai_user']=%s;$_REQUEST['echo_ai_connect_nonce']=$_POST['echo_ai_connect_nonce']="
               "wp_create_nonce('echo_ai_connect_save');echo_ai_connect_page();" % (post, who))


def home():
    r = httpx.get(STAND + "/", verify=_ctx(), timeout=30)
    assert r.status_code == 200
    return r.text


@pytest.fixture
def plugin(pw):  # noqa: F811
    """Архив, который отдает кабинет, распакован как при «Загрузить плагин» и включен."""
    shutil.rmtree(PLUGINS + "/echo-ai-connect", ignore_errors=True)
    zipfile.ZipFile(io.BytesIO(ss.plugin_zip())).extractall(PLUGINS)
    php("delete_option('echo_ai_connect');delete_option('echo_ai_connect_user');"
        "foreach(get_users(array('meta_key'=>'echo_ai_connect_created')) as $x)wp_delete_user($x->ID);"
        "$r=activate_plugin('echo-ai-connect/echo-ai-connect.php');if(is_wp_error($r))exit(3);")
    yield
    php("deactivate_plugins('echo-ai-connect/echo-ai-connect.php');"
        "if(is_dir(WP_PLUGIN_DIR.'/echo-ai-connect'))delete_plugins(['echo-ai-connect/echo-ai-connect.php']);")


def adapter(pw, user):  # noqa: F811
    return factory(WordPressCredentials(STAND, user, pw[user]))


def test_author_needs_admin_permission_and_writes_only_three_values(plugin, pw):  # noqa: F811
    with adapter(pw, "author_test") as a:
        assert a.connect_state() == {"can_write": False, "values": EMPTY}
        with pytest.raises(EditError, match="forbidden"):
            a.connect_write(EMPTY, FULL)
        assert 'mc.yandex.ru' not in home()
        assert "Сохранено" in save_form("author_test")
        assert a.connect_state()["can_write"] is True
        assert a.connect_write(EMPTY, FULL)["values"] == FULL
        with pytest.raises(EditError, match="conflict"):  # на сайте уже другое: молча не затираем
            a.connect_write(EMPTY, {**FULL, "metrika_id": "777777"})
        for bad in ("1'><script>alert(1)</script>", "123", "55 5001", "5550012345678"):
            with pytest.raises(EditError, match="unexpected"):
                a.connect_write(FULL, {**FULL, "metrika_id": bad})
        assert a.connect_state()["values"] == FULL
    with adapter(pw, "editor_test") as e:  # разрешение дано одному пользователю, а не роли
        assert e.connect_state()["can_write"] is False
    page = home()
    assert site_probe.find_counters(page)["ids"] == ["555001"]
    assert '<meta name="yandex-verification" content="%s" />' % UIN in page
    assert page.index("yandex-verification") < page.index("</head>")


def test_admin_form_rejects_code_and_shows_no_input_back_in_notice(plugin):
    out = save_form(metrika_id="<script>x</script>")
    assert "Не сохранено" in out and "<script>x" not in out
    save_form(metrika_id="555001")
    assert site_probe.find_counters(home())["ids"] == ["555001"]
    save_form()
    assert "mc.yandex.ru" not in home() and php("var_dump(get_option('echo_ai_connect'));").strip() == "bool(false)"


def test_form_opened_before_our_write_does_not_erase_it(plugin, pw):  # noqa: F811
    """Раунд 14, п. 9: форма открыта пустой, Echo поставил коды, в форме заполнили только поле Google."""
    save_form("author_test")
    chosen = php("echo get_option('echo_ai_connect_user');")
    with adapter(pw, "author_test") as a:
        assert a.connect_write(EMPTY, FULL)["values"] == FULL
        google = "g" * 30
        was = {**EMPTY, "echo_ai_user": chosen}
        assert "Сохранено" in save_form("author_test", was=was, google_verification=google)
        assert a.connect_state() == {"can_write": True, "values": {**FULL, "google_verification": google}}


def dzen_form(raw):
    """Настоящая форма метатега Дзена с проверкой nonce."""
    return php("$_POST['echo_dzen_tag']=wp_slash(%s);$_REQUEST['echo_ai_connect_dzen_nonce']="
               "$_POST['echo_ai_connect_dzen_nonce']=wp_create_nonce('echo_ai_connect_dzen');echo_ai_connect_page();"
               % json.dumps(raw).replace("$", "\\$"))


def test_dzen_tag_is_only_on_the_home_page_and_leaves_with_the_plugin(plugin):
    """Issue #1928: администратор может вставить строку из Студии Дзена и в самом плагине."""
    save_form(**FULL)
    line = '<meta name="zen-verification" content="AbC123_-xyz=">'
    assert "Сохранено" in dzen_form("  <meta name='zen-verification' content='AbC123_-xyz=' /> ")
    page = home()
    assert page.count(line) == 1 and page.index(line) < page.index("</head>") and "yandex-verification" in page
    post = json.loads(php("wp_insert_post(array('post_title'=>'Т0','post_status'=>'publish'));"
                          "update_option('posts_per_page',1);echo wp_json_encode(get_permalink(wp_insert_post("
                          "array('post_title'=>'Т','post_status'=>'publish'))));"))
    try:
        for url in (post, STAND + "/?paged=2"):  # /page/2/ это тоже is_front_page()
            r = httpx.get(url, verify=_ctx(), timeout=30, follow_redirects=True)
            assert r.status_code == 200 and "zen-verification" not in r.text, url
    finally:
        php("update_option('posts_per_page',10);")
    out = dzen_form('<meta name="robots" content="noindex">')
    assert "Не сохранено" in out and "noindex" not in out and line in home()
    php("$_POST['echo_ai_connect_dzen_nonce']='x';$_POST['echo_dzen_tag']='';"
        "add_filter('wp_die_handler',fn()=>function(){exit(0);});echo_ai_connect_page();")
    assert line in home()  # чужой nonce
    pages = json.loads(php("$p=fn($t)=>wp_insert_post("
                           "array('post_title'=>$t,'post_type'=>'page','post_status'=>'publish'));"
                           "$a=$p('Г');$b=$p('З');update_option('show_on_front','page');update_option('page_on_front',$a);"
                           "update_option('page_for_posts',$b);echo wp_json_encode(get_permalink($b));"))
    try:
        assert line in home() and "zen-verification" not in httpx.get(
            pages, verify=_ctx(), timeout=30, follow_redirects=True).text
    finally:
        php("update_option('show_on_front','posts');")
    save_form()  # прежняя форма метатег не трогает
    assert line in home() and "Метатег Дзена убран" in dzen_form("") and "zen-verification" not in home()
    dzen_form(line)
    php("deactivate_plugins('echo-ai-connect/echo-ai-connect.php');delete_plugins(['echo-ai-connect/echo-ai-connect.php']);")
    assert php("var_dump(get_option('echo_ai_connect_dzen_tag'));").strip() == "bool(false)"


def test_dzen_tag_from_the_cabinet_needs_the_same_right_as_the_codes(plugin, pw):  # noqa: F811
    url, line = STAND + "/wp-json/echo-ai-connect/v1/dzen", '<meta name="zen-verification" content="AbC123">'

    def send(tag, user="author_test"):
        auth = (user, pw[user]) if user else None
        return httpx.post(url, verify=_ctx(), auth=auth, json={"tag": tag}, timeout=30)

    assert send(line).status_code == 403 and send(line, None).status_code == 401 and line not in home()
    save_form("author_test")
    assert send(line).json() == {"tag": line} and line in home()
    for bad in ('<meta name="robots" content="noindex">', None, ["x"], line + "<script>"):
        assert send(bad).status_code == 422 and line in home()
    assert send(line, "editor_test").status_code == 403
    with adapter(pw, "author_test") as a:  # так его ставит кабинет
        assert dzen_setup.install(a, "Other123") is None and dzen_setup.line("Other123") in home()
    with adapter(pw, "editor_test") as e:
        assert dzen_setup.install(e, "AbC123") == "forbidden" and line not in home()
    assert send("").json() == {"tag": ""} and "zen-verification" not in home()


def test_corrupted_option_never_reaches_the_page(plugin):
    php("update_option('echo_ai_connect',['metrika_id'=>'1);alert(1);//','yandex_verification'=>'\"><script>']);")
    page = home()
    assert "alert(1)" not in page and "yandex-verification" not in page


def test_anonymous_cannot_read_or_write(plugin):
    url = STAND + "/wp-json/echo-ai-connect/v1/settings"
    assert httpx.get(url, verify=_ctx()).status_code == 401
    assert httpx.post(url, verify=_ctx(), json={"expected": EMPTY, "values": FULL}).status_code == 401


def test_uninstall_leaves_no_trace(plugin):
    save_form("author_test", **FULL)
    assert "mc.yandex.ru" in home()
    php("deactivate_plugins('echo-ai-connect/echo-ai-connect.php');"
        "$r=delete_plugins(['echo-ai-connect/echo-ai-connect.php']);if($r!==true)exit(3);")
    left = php("global $wpdb;echo $wpdb->get_var(\"SELECT COUNT(*) FROM $wpdb->options \""
               ".\"WHERE option_name LIKE '%echo_ai%'\");")
    assert left.strip() == "0" and "mc.yandex.ru" not in home() and not os.path.exists(PLUGINS + "/echo-ai-connect")


class StandWorld(SiteWorld):
    """Сайт клиента: настоящий WordPress стенда. Пробу главной делает тест (боевая не ходит на внутренние адреса)."""

    def __init__(self):
        super().__init__("127.0.0.1")
        self.url = STAND

    def wordpress(self, creds):
        return factory(creds)

    def meta_tag(self):
        page = home()
        return UIN if 'name="yandex-verification" content="%s"' % UIN in page else None

    def on_page(self):
        return site_probe.find_counters(home())["ids"]


def test_whole_path_on_the_stand_and_undo(db, plugin, pw, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")
    world = StandWorld()
    cid, uid = make(db, world)
    connect_author(db, cid, pw)
    begin(db, cid, uid, ALL)
    go(db, cid, world)
    assert codes(db, cid) == ["allow_plugin"] and world.created == 1 and "mc.yandex.ru" not in home()
    save_form("author_test")
    go(db, cid, world)
    go(db, cid, world)
    view = ss.view(db, cid)
    assert view["steps"] == {"counter": True, "webmaster": True, "code": True, "data": False} and view["needs"] == []
    world.visits[70001] = 1
    go(db, cid, world)
    assert ss.view(db, cid)["status"] == "done" and world.created == 1
    ss.undo(db, cid, ops(db, cid, "install_wordpress")[0].id, user_id=uid, runner=ss.InlineRunner(), deps=world)
    assert ops(db, cid, "install_wordpress")[0].status == "rolled_back" and "mc.yandex.ru" not in home()


def allow(state="s" * 60, user="admin_test", old=False):
    """Нажатие «Разрешить» в браузере администратора: настоящий вход, страница плагина, форма с nonce."""
    import re
    php("wp_set_password('stand-pass-1', get_user_by('login','%s')->ID);" % user)
    with httpx.Client(base_url=STAND, verify=_ctx(), timeout=30) as browser:
        browser.cookies.set("wordpress_test_cookie", "WP%20Cookie%20check")
        assert browser.post("/wp-login.php", data={"log": user, "pwd": "stand-pass-1", "wp-submit": "1",
                                                   "testcookie": "1"}).status_code == 302
        page = browser.get("/wp-admin/options-general.php", params={"page": "echo-ai-connect", "echo_state": state})
        ours = page.text.partition('admin-post.php"><input type="hidden" name="action" value="echo_ai_connect_allow"')
        form = dict(re.findall(r'<input type="hidden" (?:id="\w+" )?name="(\w+)" value="([^"]*)"',
                               ours[2].split("</form>", 1)[0])) if ours[1] else {}
        if form:
            form["action"] = "echo_ai_connect_allow"
            assert 'name="echo_old_posts"' in ours[2] and " checked" not in ours[2].split("</form>", 1)[0]
            if old:
                form["echo_old_posts"] = "1"
        return page, browser.post("/wp-admin/admin-post.php", data=form) if form else None


def test_allow_button_creates_an_author_and_returns_only_to_us(plugin):
    from urllib.parse import parse_qs, urlsplit
    index = httpx.get(STAND + "/wp-json/", verify=_ctx(), timeout=30).json()
    assert "/echo-ai-connect/v1/connect" in index["routes"]
    page, done = allow()
    assert "Подключить сайт к Echo AI" in page.text and done.status_code == 303
    assert "метатег, которым Дзен подтверждает сайт" in page.text and "/dzen.xml" in page.text  # на что соглашаются
    where = urlsplit(done.headers["location"])
    assert where.scheme + "://" + where.netloc + where.path == (
        "https://api.echo-ai.tech/api/connections/wordpress/callback")
    got = {k: v[0] for k, v in parse_qs(where.query).items()}
    assert got["state"] == "s" * 60 and got["site_url"] == STAND
    creds = WordPressCredentials(STAND, got["user_login"], got["password"])
    with factory(creds) as adapter:
        report = adapter.check_access()
        assert report.ok and report.can_publish and not report.can_reconcile  # «Автор», лишних прав нет
        assert adapter.introspect()[0] == "app_password"
    # этому же пользователю открыты три поля плагина
    r = httpx.get(STAND + "/wp-json/echo-ai-connect/v1/settings", auth=(got["user_login"], got["password"]),
                  verify=_ctx(), timeout=30)
    assert r.json()["can_write"] is True
    # повторное нажатие: тот же пользователь, новый пароль
    again = {k: v[0] for k, v in parse_qs(urlsplit(allow()[1].headers["location"]).query).items()}
    assert again["user_login"] == got["user_login"] and again["password"] != got["password"]


def test_readers_see_the_company_and_the_admin_may_rename_it(plugin):
    """Автор статьи для читателя это компания (Issue #2075). Прежнюю установку меняем один раз, выбор человека нет."""
    title, seen = 'Кухни "Вега" & Ко', 'Кухни "Вега" &amp; Ко'
    was = php("echo get_option('blogname');")

    def ours(change=""):
        return json.loads(php(change + "$u=get_userdata(echo_ai_connect_ours()->ID);"
                              "echo wp_json_encode(array($u->display_name,$u->first_name));"))
    try:
        php("update_option('blogname','%s');" % title)
        page, done = allow()
        assert "читатели увидят: «Кухни &quot;Вега&quot; &amp; Ко»" in page.text and done.status_code == 303
        first = ours()
        assert first == [seen, "Echo AI"]
        creds = creds_of(done)
        post = rest(creds, "POST", "/posts", json={"title": "Кто автор", "content": "Текст", "status": "publish"})
        assert post.status_code == 201
        feed = html.unescape(httpx.get(STAND + "/?feed=rss2", verify=_ctx(), timeout=30).text)
        assert feed.count("<title>Кто автор</title>") == feed.count("<dc:creator><![CDATA[%s]]>" % title) == 1
        # прежняя версия плагина: автор «Echo AI», отметки о замене нет
        old = "wp_update_user(array('ID'=>echo_ai_connect_ours()->ID,'display_name'=>'Echo AI','first_name'=>''));"
        assert ours(old + "delete_option('echo_ai_connect_named');") == ["Echo AI", ""]
        with factory(creds) as a:
            assert a.check_access().ok
        assert ours()[0] == "Echo AI"  # запросы самого Echo AI имя не меняют
        # запись не удалась: отметки нет, попробуем снова; вписанное администратором имя не затираем
        fail = "add_filter('wp_pre_insert_user_data','__return_empty_array');echo_ai_connect_rename();"
        php("wp_update_user(array('ID'=>echo_ai_connect_ours()->ID,'first_name'=>'Анна'));" + fail)
        assert ours() == ["Echo AI", "Анна"]
        assert php("var_dump(get_option('echo_ai_connect_named'));").strip() == "bool(false)"
        php("echo_ai_connect_rename();")
        assert ours() == [seen, "Анна"]
        php("wp_update_user(array('ID'=>echo_ai_connect_ours()->ID,'first_name'=>''));")
        assert ours(old + "delete_option('echo_ai_connect_named');") == ["Echo AI", ""]
        allow()  # администратор зашел в админку
        assert ours() == first
        assert ours(old)[0] == "Echo AI"
        page, _ = allow()
        assert ours()[0] == "Echo AI" and "читатели увидят: «Echo AI»" in page.text  # вернул сам: его выбор
    finally:
        php("update_option('blogname','%s');" % was)


def test_allow_needs_admin_state_and_untouched_author_role(plugin, pw):  # noqa: F811
    page, done = allow(state="короткая<script>")
    assert done is None and "Подключить сайт к Echo AI" not in page.text and "короткая" not in page.text
    page, done = allow(user="author_test")
    assert done is None and page.status_code == 403
    php("get_role('author')->add_cap('unfiltered_html');")
    try:
        page, done = allow()
        assert done is None and "Роль «Автор» на сайте изменена" in page.text
    finally:
        php("get_role('author')->remove_cap('unfiltered_html');")
    # выбранный раньше пользователь права писать поля не теряет
    creds = pw["author_test"]
    php("update_option('echo_ai_connect_user', get_user_by('login','author_test')->ID);")
    allow()
    r = httpx.get(STAND + "/wp-json/echo-ai-connect/v1/settings", auth=("author_test", creds),
                  verify=_ctx(), timeout=30)
    assert r.json()["can_write"] is True
    # пароль, которым за час ни разу не вошли, следующее нажатие убирает, свежий и рабочий остаются
    listed = ("$u=get_users(array('role'=>'author','meta_key'=>'echo_ai_connect_created','meta_value'=>'1'))[0];"
              "$p=WP_Application_Passwords::get_user_application_passwords($u->ID);")
    save = "update_user_meta($u->ID,WP_Application_Passwords::USERMETA_KEY_APPLICATION_PASSWORDS,$p);"
    php(listed + "$p=array_slice($p,-1);$old=$p[0];$old['created']-=7200;$old['name']='old';"
        "$old['uuid']='00000000-0000-4000-8000-000000000001';$used=$old;$used['uuid'][35]='2';$used['name']='used';$used['last_used']=1;"
        "$p=array($old,$used,$p[0]);" + save)
    page, done = allow()
    assert done.status_code == 303, done.text[-300:]
    left = php(listed + "echo implode(',',array_column($p,'uuid'));")
    assert "000000000001" not in left and "000000000002" in left and left.count(",") == 2
    # лишнее право у роли или у самого пользователя, сеть чужих записей не открываем
    php("get_role('author')->add_cap('edit_others_posts');")
    try:
        assert allow()[1] is None
    finally:
        php("get_role('author')->remove_cap('edit_others_posts');")
    # пользователь плагина получил другую роль: чужими правами не пользуемся, создаем нового
    first = allow()[1].headers["location"]
    php("foreach(get_users(array('meta_key'=>'echo_ai_connect_created','meta_value'=>'1')) as $x){"
        "$x->set_role('editor');}")
    second = allow()[1].headers["location"]
    assert first.split("user_login=")[1].split("&")[0] != second.split("user_login=")[1].split("&")[0]


# ---------- отметка «старые записи» (Issue #1590) ----------

OURS = "$u=get_users(array('role'=>'author','meta_key'=>'echo_ai_connect_created','meta_value'=>'1'))[0];"


def creds_of(done):
    from urllib.parse import parse_qs, urlsplit
    got = {k: v[0] for k, v in parse_qs(urlsplit(done.headers["location"]).query).items()}
    return WordPressCredentials(STAND, got["user_login"], got["password"])


def rest(creds, method, route, **kw):
    return httpx.request(method, STAND + "/wp-json/wp/v2" + route, auth=(creds.username, creds.app_password),
                         verify=_ctx(), timeout=30, **kw)


def made_by_admin(**post):
    fields = "".join(",'%s'=>'%s'" % item for item in post.items())
    return int(php("echo wp_insert_post(array('post_title'=>'Старая','post_content'=>'Текст'%s));" % fields))


def old_right():
    return php(OURS + "echo user_can($u->ID,'edit_others_posts')?'yes':'no';").strip() == "yes"


def test_tick_opens_only_published_posts_of_other_people(plugin):
    slug = "staraya-" + uuid.uuid4().hex[:8]
    post, draft = made_by_admin(post_status="publish", post_name=slug), made_by_admin(post_status="draft")
    private = made_by_admin(post_status="private")
    secret = made_by_admin(post_status="publish", post_password="tajna")
    sheet, block = made_by_admin(post_status="publish", post_type="page"), made_by_admin(
        post_status="publish", post_type="wp_block")
    comment = int(php("echo wp_insert_comment(array('comment_post_ID'=>%d,'comment_content'=>'x',"
                      "'comment_approved'=>1));"
                      % post))
    edit = {"json": {"title": "Новая"}}
    plain = creds_of(allow()[1])
    assert not old_right() and rest(plain, "POST", "/posts/%d" % post, **edit).status_code == 403
    # список с паролем записи WordPress 6.4 отдает любому «Автору» и без отметки: отметка здесь ничего не добавляет
    assert "tajna" in rest(plain, "GET", "/posts", params={"context": "edit", "include": secret}).text

    creds = creds_of(allow(old=True)[1])
    assert creds.username == plain.username and old_right()
    with factory(creds) as a:
        report = a.check_access()
        assert report.ok and report.can_publish and report.can_reconcile and a.connect_state()["can_write"] is True
        assert a.read_post(post).title == "Старая"
    assert rest(creds, "POST", "/posts/%d" % post, **edit).json()["title"]["raw"] == "Новая"
    closed = {"/posts/%d" % draft: "/posts", "/posts/%d" % private: "/posts", "/posts/%d" % secret: "/posts",
              "/pages/%d" % sheet: "/pages",
              "/blocks/%d" % block: "/blocks", "/comments/%d" % comment: "/comments"}
    for route in closed:
        body = {"json": {"content": "взлом"}}
        assert rest(creds, "POST", route, **body).status_code in (401, 403), route
        assert rest(creds, "DELETE", route).status_code in (401, 403), route
    assert rest(creds, "DELETE", "/posts/%d" % post).status_code == 403
    for item in (draft, secret):
        assert rest(creds, "GET", "/posts/%d" % item, params={"context": "edit"}).status_code == 403
    assert rest(creds, "POST", "/users/1", json={"name": "x"}).status_code == 403

    # обходы права удалять: корзина и черновик через статус (и XML-RPC, где WordPress это пропускает), запись себе
    assert rest(creds, "POST", "/posts/%d" % post, json={"status": "draft", "author": int(php(OURS + "echo $u->ID;")),
                                                         "slug": "drugoy", "password": "x"}).status_code == 200
    xml = "".join("<param><value>%s</value></param>" % v for v in (
        "<int>1</int>", creds.username, creds.app_password, "<int>%d</int>" % post,
        "<struct><member><name>post_status</name><value>trash</value></member></struct>"))
    call = "<methodCall><methodName>wp.editPost</methodName><params>%s</params></methodCall>" % xml
    answer = httpx.post(STAND + "/xmlrpc.php", verify=_ctx(), timeout=30, headers={"Content-Type": "text/xml"},
                        content=call)
    assert "<fault>" in answer.text
    assert rest(creds, "DELETE", "/posts/%d" % post).status_code == 403
    left = json.loads(php("$p=get_post(%d);echo wp_json_encode(array($p->post_status,$p->post_author,$p->post_password,"
                          "$p->post_title,$p->post_name));" % post))
    assert left == ["publish", php("echo get_current_user_id();"), "", "Новая", slug]
    # роль понизили: личное право осталось бы, но чужие черновики и удаление закрыты по-прежнему,
    # новое «Разрешить» его снимает
    php(OURS + "$u->set_role('contributor');")
    assert rest(creds, "POST", "/posts/%d" % draft, json={"title": "x"}).status_code == 403
    assert rest(creds, "DELETE", "/posts/%d" % draft).status_code == 403
    old_user = "get_user_by('login','%s')" % creds.username
    allow()
    assert php("echo empty(%s->caps['edit_others_posts'])?'off':'on';" % old_user) == "off"
    php("foreach(get_users(array('role'=>'author','meta_key'=>'echo_ai_connect_created')) as $x)"
        "$x->set_role('subscriber');"
        "%s->set_role('author');" % old_user)
    creds = creds_of(allow(old=True)[1])
    assert creds.username == plain.username
    again = creds_of(allow()[1])  # нажали «Разрешить» без отметки: старые записи закрыты и прежнему паролю
    assert again.username == creds.username and not old_right()
    for who in (creds, again):
        assert rest(who, "POST", "/posts/%d" % post, **edit).status_code == 403
        assert rest(who, "POST", "/posts", json={"title": "Своя", "status": "draft"}).status_code == 201


def test_title_edit_keeps_the_video_and_scripts_of_the_post(plugin, pw):  # noqa: F811
    """Без защиты плагина WordPress вырезал бы их при правке одного заголовка: у «Автора» нет unfiltered_html."""
    text = ('<p style="color:red;display:grid">A & B</p><iframe src="https://video.example/1"></iframe>'
            '<script>var a = "x";</script><form><input name="q"></form> it\\\\s')
    post = made_by_admin(post_status="publish", post_content="x", post_excerpt="<script>y</script>")
    php("global $wpdb;$wpdb->update($wpdb->posts,array('post_content'=>base64_decode('%s')),array('ID'=>%d));"
        "clean_post_cache(%d);" % (base64.b64encode(text.encode()).decode(), post, post))
    creds = creds_of(allow(old=True)[1])
    # сервер узнает о защите по ответу плагина: она есть только у пользователя, которого создал плагин
    url = STAND + "/wp-json/echo-ai-connect/v1/settings"
    assert httpx.get(url, auth=(creds.username, creds.app_password), verify=_ctx()).json()["keeps_text"] is True
    save_form("author_test")
    assert httpx.get(url, auth=("author_test", pw["author_test"]), verify=_ctx()).json()["keeps_text"] is False
    with factory(creds) as a:
        before = a.read_post(post)
        after = a.update_post(post, "title", "Новый заголовок")
        assert after.title == "Новый заголовок" and after.modified >= before.modified
        assert (after.content_sha256, after.excerpt) == (before.content_sha256, before.excerpt)
        assert before.content_sha256 == hashlib.sha256(text.encode()).hexdigest()
        a.update_post(post, "excerpt", "Описание")
        assert a.read_post(post).content_sha256 == before.content_sha256
    # клиент стер текст и вернулся к версии, которую WordPress сохранил после нашей правки: видео на месте
    php("wp_update_post(array('ID'=>%d,'post_content'=>'стерто'));wp_restore_post_revision("
        "array_values(wp_get_post_revisions(%d))[1]->ID);" % (post, post))
    assert php("echo base64_encode(get_post(%d)->post_content);" % post) == base64.b64encode(text.encode()).decode()
    # чужое автосохранением не протащить: измененный текст WordPress чистит как прежде
    draft = rest(creds, "POST", "/posts/%d/autosaves" % post, json={"content": text + "<script>evil()</script>"})
    assert draft.status_code == 200 and "<script" not in draft.json()["content"]["raw"]


def test_small_edit_keeps_the_date_of_the_post(plugin):
    """Правка заголовка, описания и наша ссылка статью не обновляют: сайт не показывает новую дату."""
    from echo_api.publishing import wp_links as wl
    creds = creds_of(allow(old=True)[1])
    goal = php("echo get_permalink(%d);" % made_by_admin(post_status="publish", post_type="page",
                                                         post_name="d" + uuid.uuid4().hex[:8]))
    age = ("global $wpdb;$wpdb->update($wpdb->posts,array('post_date'=>'%s','post_modified'=>'%s',"
           "'post_modified_gmt'=>'%s'),array('ID'=>%d));clean_post_cache(%d);")
    dates = "$p=get_post(%d);echo $p->post_date.' '.$p->post_modified.' '.$p->post_modified_gmt;"
    old = "2025-03-01 10:00:00"
    text = STYLES["html"]
    place = wl.places(text, "Доставка и сборка кухни")[0]
    new = wl.add(text, place, goal)
    link = {"style": "html", "at": len(text[:place.at].encode()), "words": place.words, "url": goal,
            "before_sha256": wl.sha(text), "after_sha256": wl.sha(new)}
    theirs = made_by_admin(post_status="publish", post_name="m" + uuid.uuid4().hex[:8])
    ours = rest(creds, "POST", "/posts", json={"title": "Своя", "content": "Текст", "status": "publish"}).json()["id"]
    with factory(creds) as a:
        for post in (theirs, ours):
            put(post, text)
            php(age % (old, old, old, post, post))
            was = php(dates % post)
            assert was == " ".join([old] * 3)
            a.update_post(post, "title", "Новый заголовок")
            a.update_post(post, "excerpt", "Описание")
            a.put_link(post, link)
            assert php(dates % post) == was and text_of(post) == new
            assert old[:10] in httpx.get(STAND + "/wp-json/wp/v2/posts/%d" % post, verify=_ctx()).json()["modified"]
            a.put_link(post, link, undo=True)
            assert php(dates % post) == was
            # версии для возврата датированы временем правки, а не старой датой записи
            shown = php("$r=array_values(wp_get_post_revisions(%d))[0];echo min($r->post_date,$r->post_modified,"
                        "$r->post_modified_gmt);" % post)
            assert shown > "2026"
            # текст изменился: дата новая
            assert rest(creds, "POST", "/posts/%d" % post, json={"content": "Другой текст"}).status_code == 200
            assert php(dates % post).split()[2] > "2026"
            # правит сам клиент: его дату не трогаем
            php((age + "wp_update_post(array('ID'=>%d,'post_title'=>'x'));") % (old, old, old, post, post, post))
            assert php(dates % post).split()[2] > "2026"
    draft = rest(creds, "POST", "/posts", json={"title": "Ч", "content": "Текст", "status": "draft"}).json()["id"]
    php(age % (old, old, old, draft, draft))
    assert rest(creds, "POST", "/posts/%d" % draft, json={"status": "publish"}).status_code == 200
    assert php(dates % draft).split()[2] > "2026"  # выход черновика это новая запись


def xmlrpc(creds, post, field, value):
    params = "".join("<param><value>%s</value></param>" % v for v in (
        "<int>1</int>", creds.username, creds.app_password, "<int>%d</int>" % post,
        "<struct><member><name>%s</name><value>%s</value></member></struct>" % (field, value)))
    return httpx.post(STAND + "/xmlrpc.php", verify=_ctx(), timeout=30, headers={"Content-Type": "text/xml"},
                      content="<methodCall><methodName>wp.editPost</methodName><params>%s</params></methodCall>"
                              % params).text


def test_earlier_versions_of_a_foreign_post_stay_untouched(plugin):
    """Версии это возврат клиента: испорченную или перевешенную на свою запись версию он уже не вернет."""
    post = made_by_admin(post_status="publish")
    php("wp_update_post(array('ID'=>%d,'post_content'=>'Второй'));" % post)
    version = int(php("echo array_values(wp_get_post_revisions(%d))[0]->ID;" % post))
    creds = creds_of(allow(old=True)[1])
    mine = rest(creds, "POST", "/posts", json={"title": "Своя", "status": "publish"}).json()["id"]
    shown = "$r=get_post(%d);echo wp_json_encode(array($r->post_content,$r->post_parent));" % version
    before = php(shown)
    for field, value in (("post_content", "STERTO"), ("post_parent", "<int>%d</int>" % mine)):
        assert "<fault>" in xmlrpc(creds, version, field, value), field
    assert rest(creds, "DELETE", "/posts/%d/revisions/%d" % (post, version), params={"force": True}).status_code == 403
    assert php(shown) == before
    # наша правка по-прежнему оставляет версию, и клиент по ней вернет прежнее
    assert rest(creds, "POST", "/posts/%d" % post, json={"title": "Новая"}).status_code == 200
    seen = rest(creds, "GET", "/posts/%d/revisions" % post)
    assert seen.status_code == 200 and seen.json()[0]["title"]["rendered"] == "Новая"
    php("wp_restore_post_revision(%d);" % version)
    assert php("echo get_post(%d)->post_title;" % post) == "Старая"


def test_changed_rights_of_our_user_do_not_hide_the_way_to_close(plugin):
    allow(old=True)
    php(OURS + "$u->add_role('subscriber');")
    form = "$_REQUEST['echo_ai_connect_old_nonce']=$_POST['echo_ai_connect_old_nonce']=" \
           "wp_create_nonce('echo_ai_connect_old');echo_ai_connect_page();"
    assert "Закрыть старые записи" in php("echo_ai_connect_page();") and old_right()
    assert "закрыты" in php(form) and not old_right()


def test_connected_client_uses_the_settings_page_and_keeps_the_password(plugin):
    creds = creds_of(allow()[1])
    form = "%s$_REQUEST['echo_ai_connect_old_nonce']=$_POST['echo_ai_connect_old_nonce']=" \
           "wp_create_nonce('echo_ai_connect_old');echo_ai_connect_page();"
    assert "может исправлять старые записи" in php(form % "$_POST['echo_old_posts']='1';") and old_right()
    with factory(creds) as a:
        assert a.check_access().can_reconcile
    assert "закрыты" in php(form % "") and not old_right()
    with factory(creds) as a:
        assert a.check_access().ok and not a.check_access().can_reconcile
    assert "1" not in php("$_POST['echo_ai_connect_old_nonce']='x';$_POST['echo_old_posts']='1';"
                          "add_filter('wp_die_handler',fn()=>function(){exit(0);});echo_ai_connect_page();echo '1';")
    assert not old_right()  # чужой nonce


def test_update_keeps_the_tick_and_switching_off_drops_it(plugin, tmp_path):
    allow(old=True)
    archive = tmp_path / "echo-ai-connect.zip"
    archive.write_bytes(ss.plugin_zip())
    php("require_once ABSPATH.'wp-admin/includes/class-wp-upgrader.php';define('FS_METHOD','direct');"
        "$r=(new Plugin_Upgrader(new Automatic_Upgrader_Skin()))->install('%s',array('overwrite_package'=>true));"
        "if($r!==true)exit(3);" % archive)
    assert php("echo is_plugin_active('echo-ai-connect/echo-ai-connect.php')?'on':'off';") == "on" and old_right()
    php("deactivate_plugins('echo-ai-connect/echo-ai-connect.php');")
    assert not old_right()


def test_reconcile_with_the_tick_never_takes_a_hidden_post_for_a_missing_one(plugin):
    """Вместе с правом включается автоматическая сверка публикаций: скрытая от нас запись не «не найдено»."""
    from test_publishing_wordpress import LATE

    slug, key = "stand-" + uuid.uuid4().hex[:8], "echo-1-" + str(uuid.uuid4().int % 10**9)
    with factory(creds_of(allow(old=True)[1])) as a:
        assert a.reconcile(key, slug, **LATE).outcome == base.NOT_FOUND
        content = "<!-- ref:%s --> Текст" % a._token(key)
        mine = made_by_admin(post_status="publish", post_name=slug, post_content=content)
        assert a.reconcile(key, slug, **LATE).outcome == base.FOUND  # автора сменили, запись вышла
        for status in ("draft", "private", "trash"):
            php("wp_update_post(array('ID'=>%d,'post_status'=>'%s'));" % (mine, status))
            with pytest.raises(base.ReconcileError, match="не видно"):
                a.reconcile(key, slug, **LATE)


def put(post, text):
    """Текст записи прямо в базе сайта: так он лежит у записей, которые писал администратор."""
    php("global $wpdb;$wpdb->update($wpdb->posts,array('post_content'=>base64_decode('%s')),array('ID'=>%d));"
        "clean_post_cache(%d);"
        % (base64.b64encode(text.encode()).decode(), post, post))


def text_of(post):
    return base64.b64decode(php("echo base64_encode(get_post(%d)->post_content);" % post)).decode()


HARD = ('<p style="color:red;display:grid" onclick="x()">A & B</p><iframe src="https://video.example/1"></iframe>'
        '<script>var a = "x\\n";</script><form><input name="q"></form><svg><path d="M0"/></svg>'
        '<a href="https://o.example" target="_blank">o</a>')
STYLES = {
    "wrap": "<p>В цену входят доставка и сборка кухни.</p>" + HARD, "html": "<p>О кухнях 🙂 it's.</p>" + HARD,
    "text": "Первый абзац о кухнях.\r\n\r\nВторой абзац.\r\n\r\n<h2>Видео</h2>" + HARD,
    "block": "<!-- wp:paragraph -->\n<p>О кухнях.</p>\n<!-- /wp:paragraph -->\n\n"
             "<!-- wp:html -->\n" + HARD + "\n<!-- /wp:html -->"}


def test_plugin_puts_one_link_and_keeps_every_other_byte(plugin, pw):  # noqa: F811
    """Этап 2: текст, который WordPress «Автору» вычистил бы, остается прежним и со ссылкой, и после возврата."""
    from echo_api.publishing import wp_links as wl
    creds = creds_of(allow(old=True)[1])
    page = made_by_admin(post_status="publish", post_type="page", post_name="d" + uuid.uuid4().hex[:8])
    goal = php("echo get_permalink(%d);" % page)
    row = ("echo md5(serialize(array_diff_key((array)get_post(%d),"
           "array_flip(array('post_content','post_modified','post_modified_gmt')))));")
    with factory(creds) as a:
        for style, text in STYLES.items():
            post = made_by_admin(post_status="publish", post_name="l" + uuid.uuid4().hex[:8])
            put(post, text)
            other = php(row % post)
            assert a.link_state(post) == {"content_sha256": wl.sha(text), "builder": False, "rewrite": True}
            st = a.read_post(post, text=True)
            assert st.content == text
            place = wl.places(text, "Доставка и сборка кухни")[0]
            assert place.style == style and wl.in_page(place.para, wl.page_words(st.rendered))
            new = wl.add(text, place, goal)
            link = {"style": style, "at": len(text[:place.at].encode()), "words": place.words, "url": goal,
                    "before_sha256": wl.sha(text), "after_sha256": wl.sha(new)}
            with pytest.raises(EditError, match="refused"):
                a.put_link(post, {**link, "url": "https://evil.example/x/"})
            with pytest.raises(EditError, match="refused"):  # получился бы не тот текст, о котором договорились
                a.put_link(post, {**link, "after_sha256": "0" * 64})
            with pytest.raises(EditError, match="conflict"):
                a.put_link(post, {**link, "before_sha256": "0" * 64})
            assert text_of(post) == text
            assert a.put_link(post, link) == wl.sha(new) and text_of(post) == new and php(row % post) == other
            shown = a.read_post(post, text=True).rendered
            assert wl.has(shown, goal, STAND) and shown.count(goal) == 1
            version = php("echo base64_encode(array_values(wp_get_post_revisions(%d))[0]->post_content);" % post)
            assert base64.b64decode(version).decode() == new  # и версия, которую сохранил WordPress, целая
            assert a.put_link(post, link, undo=True) == wl.sha(text)
            assert text_of(post) == text and php(row % post) == other
            # обычным сохранением тот же текст «Автор» не пронесет: право прежнее
            saved = rest(creds, "POST", "/posts/%d" % post, json={"content": new}).json()
            assert "<script" not in saved["content"]["raw"]
        closed = [made_by_admin(post_status="draft"), made_by_admin(post_status="publish", post_type="page"),
                  made_by_admin(post_status="publish", post_password="x"), 999999]
        assert [a.link_state(p) for p in closed] == [None] * 4
        for page_or_locked in closed[1:3]:
            put(page_or_locked, text)
            with pytest.raises(EditError, match="forbidden"):
                a.put_link(page_or_locked, link)
            assert text_of(page_or_locked) == text
        # текст показывает конструктор или его пишут в другом виде (Markdown): ссылку в записи не ставим
        for built_by in ("update_post_meta(%d,'_elementor_edit_mode','builder');",
                         "global $wpdb;$wpdb->update($wpdb->posts,array('post_content_filtered'=>'# x'),"
                         "array('ID'=>%d));"):
            built = made_by_admin(post_status="publish")
            put(built, text)
            php(built_by % built)
            assert a.link_state(built)["builder"] is True
            with pytest.raises(EditError, match="refused"):
                a.put_link(built, link)
            assert text_of(built) == text
        # уведомления о ссылках на сайте включены: обычная правка их ставит в очередь, наша нет
        put(post, text)
        php("update_option('default_pingback_flag',1);")
        try:
            php("delete_post_meta(%d,'_pingme');" % post)
            assert a.put_link(post, link) and php("echo get_post_meta(%d,'_pingme',true);" % post) == ""
            a.put_link(post, link, undo=True)
            php("wp_update_post(array('ID'=>%d,'post_excerpt'=>'x'));" % post)
            assert php("echo get_post_meta(%d,'_pingme',true);" % post) == "1"  # уведомление, когда оно есть, видно
        finally:
            php("update_option('default_pingback_flag',0);")
    save_form("author_test")
    with adapter(pw, "author_test") as other_user, adapter(pw, "editor_test") as editor:
        assert other_user.link_state(post) is None and editor.link_state(post) is None
    url = STAND + "/wp-json/echo-ai-connect/v1/link/%d" % post
    assert httpx.get(url, verify=_ctx()).status_code == 401
    assert httpx.post(url, verify=_ctx(), json=link).status_code == 401
    allow()  # отметку сняли
    with factory(creds) as a:
        assert a.link_state(post) is None
        with pytest.raises(EditError, match="forbidden"):
            a.put_link(post, link)


LONG = "Кухню выбирают в три шага: снять размеры, решить, где плита, и только потом смотреть фасады. " * 7
ALIVE = ('<!-- wp:embed {"url":"https://youtu.be/1"} -->\n<figure class="wp-block-embed">'
         '<iframe src="https://video.example/1" allowfullscreen></iframe></figure>\n<!-- /wp:embed -->',
         '<form action="/order/" onsubmit="send(this)"><input name="q" value="it\'s \\\\ 1"></form>',
         '<div id="calc" data-key="a&b"></div><script>calc("#calc", "x\\n");</script>',
         '[contact-form-7 id="5" title="Заявка"]')
WEAK = ("<!-- wp:paragraph -->\n<p>Мы делаем кухни.</p>\n<!-- /wp:paragraph -->\n\n%s\n\n<!--more-->\n\n"
        "<p>Звоните 🙂.</p>\n%s\n"
        '<img src="/a.jpg" onerror="x()">\r\n<h2>Цены</h2>%s\n\n<p>Да.</p>%s' % ALIVE)


def text_ask(old, draft):
    """Что сервер отправит плагину: (новый текст, хеши и куски)."""
    from echo_api.publishing import wp_links as wl
    from echo_api.publishing import wp_text as wt
    new = wt.rewrite(old, draft)
    return new.after, {"before": wl.sha(old), "after": wl.sha(new.after), "parts": new.parts}


def test_plugin_rewrites_the_text_and_returns_every_byte(plugin, pw):  # noqa: F811
    """Этап 4: видео, формы и скрипты WordPress «Автору» вырезал бы, прежний текст и дата возвращаются до байта."""
    from echo_api.publishing import wp_links as wl
    old_day = "2025-03-01 10:00:00"
    creds = creds_of(allow(old=True)[1])
    post = made_by_admin(post_status="publish", post_name="t" + uuid.uuid4().hex[:8])
    # отметку «этот текст заменил плагин» через сайт не подделать
    xmlrpc(creds, post, "custom_fields",
           "<array><data><value><struct><member><name>key</name><value>_echo_ai_connect_was</value></member><member>"
           "<name>value</name><value>x</value></member></struct></value></data></array>")
    rest(creds, "POST", "/posts/%d" % post, json={"meta": {"_echo_ai_connect_was": "x"}})
    put(post, WEAK)
    php("global $wpdb;$wpdb->update($wpdb->posts,"
        "array('post_date'=>'%s','post_modified'=>'%s','post_modified_gmt'=>'%s'),"
        "array('ID'=>%d));clean_post_cache(%d);update_option('default_pingback_flag',1);"
        % (*[old_day] * 3, post, post))
    dates = "$p=get_post(%d);echo $p->post_date.'|'.$p->post_modified.'|'.$p->post_modified_gmt;" % post
    row = ("echo md5(serialize(array_diff_key((array)get_post(%d),"
           "array_flip(array('post_content','post_modified','post_modified_gmt')))));" % post)
    versions = ("echo wp_json_encode(array_map(fn($r)=>hash('sha256',$r->post_content),"
                "array_values(wp_get_post_revisions(%d))));" % post)
    marks = "echo wp_json_encode(get_post_meta(%d,'_echo_ai_connect_was'));" % post
    other = php(row)
    new, ask = text_ask(WEAK, LONG + "\n\n{{вставка 2}}\n\n## Как заказать\n\nОставьте заявку.")
    try:
        with factory(creds) as a:
            assert a.link_state(post)["rewrite"] is True
            evil = "<script>evil()</script>"
            for bad in ({**ask, "parts": [*ask["parts"], {"text": evil}]}, {**ask, "parts": ask["parts"][:-1]},
                        {**ask, "after": "0" * 64}, {**ask, "parts": None, "was": evil, "after": wl.sha(evil)},
                        {**ask, "parts": None, "was": WEAK, "after": wl.sha(WEAK)}):
                with pytest.raises(EditError, match="refused"):
                    a.put_text(post, **bad)
            with pytest.raises(EditError, match="conflict"):
                a.put_text(post, **{**ask, "before": "0" * 64})
            assert text_of(post) == WEAK and php(marks) == "[]" and php(dates) == "|".join([old_day] * 3)

            php("delete_post_meta(%d,'_pingme');" % post)
            assert a.put_text(post, **ask) == wl.sha(new)
            assert text_of(post) == new and all(piece in new for piece in ALIVE) and "Мы делаем кухни" not in new
            assert php(row) == other and php("echo get_post_meta(%d,'_pingme',true);" % post) == ""
            day = php(dates).split("|")
            assert day[0] == old_day and min(day[1:]) > "2026"  # адрес и дата выхода прежние, статья обновлена
            assert json.loads(php(versions))[:2] == [wl.sha(new), wl.sha(WEAK)]  # прежний текст цел и в версиях сайта
            page = a.read_post(post, text=True).rendered
            assert "Как заказать" in page and "<iframe" in page and "calc(" in page and "Мы делаем кухни" not in page

            back = {"before": wl.sha(new), "after": wl.sha(WEAK), "was": WEAK}
            put(post, new + " ")
            with pytest.raises(EditError, match="conflict"):  # клиент поправил статью: его правку не затираем
                a.put_text(post, **back)
            put(post, new)
            with pytest.raises(EditError, match="refused"):
                a.put_text(post, **{**back, "was": WEAK + evil})
            put(post, WEAK + " ")  # на сайте стоит не наш текст: прежний им не подменяем, даже если хеш назван верно
            with pytest.raises(EditError, match="refused"):
                a.put_text(post, **{**back, "before": wl.sha(WEAK + " ")})
            put(post, new)
            assert a.put_text(post, **back) == wl.sha(WEAK)
            assert (text_of(post), php(dates), php(row), php(marks)) == (WEAK, "|".join([old_day] * 3), other, "[]")
            # обычным сохранением тот же текст «Автор» не пронесет: право прежнее
            saved = rest(creds, "POST", "/posts/%d" % post, json={"content": new}).json()["content"]["raw"]
            assert "<script" not in saved and "<form" not in saved
            put(post, WEAK)
            for closed in (made_by_admin(post_status="draft"), made_by_admin(post_status="publish", post_type="page"),
                           made_by_admin(post_status="publish", post_password="x")):
                put(closed, WEAK)
                with pytest.raises(EditError, match="forbidden"):
                    a.put_text(closed, **ask)
                assert text_of(closed) == WEAK
            built = made_by_admin(post_status="publish")
            put(built, WEAK)
            php("update_post_meta(%d,'_elementor_edit_mode','builder');" % built)
            with pytest.raises(EditError, match="refused"):
                a.put_text(built, **ask)
            # отметку ставил прежний плагин: слов о новом тексте в ней не было
            php(OURS + "delete_user_meta($u->ID,'echo_ai_connect_rewrite');")
            assert old_right() and a.link_state(post)["rewrite"] is False
            with pytest.raises(EditError, match="forbidden"):
                a.put_text(post, **ask)
    finally:
        php("update_option('default_pingback_flag',0);")
    save_form("author_test")
    with adapter(pw, "author_test") as author, adapter(pw, "editor_test") as editor:
        for who in (author, editor):
            with pytest.raises(EditError, match="forbidden"):
                who.put_text(post, **ask)
    url = STAND + "/wp-json/echo-ai-connect/v1/text/%d" % post
    assert httpx.post(url, verify=_ctx(), json=ask).status_code == 401 and text_of(post) == WEAK


def test_wordpress_does_not_change_the_text_we_write(plugin):
    """Плагин берет наш текст, только если чистка WordPress для «Автора» его не меняет: обычная статья проходит."""
    import random

    from echo_api.publishing import wp_text as wt
    bits = ["Кухня & шкаф", "**жирно**", "*курсив*", "`код <b>`", "[слова](https://client.example/a/?x=1&y=2)",
            "5 < 6 > 3", "it's «так» \"да\"",
            "[почта](mailto:a@client.example)", "[звонок](tel:+79990000000)",
            "[ссылка](/dostavka/ 'Доставка')", "&copy; &lt;b&gt;", "🙂", "<b>тег</b>", "<https://client.example/x>", 
            "[скобки]", "[[двойные]]", "\\\\ косая", "100 % и $5", "a_b_c", "~~нет~~", "№ 1 — 2…"]
    lines = ["%s", "## %s", "### %s", "- %s\n- %s\n  - %s", "1. %s\n2. %s", "> %s", "| а | б |\n|---|:--|\n| %s | %s |",
             "%s  \n%s", "```\n%s\n```", "---", "%s\n%s"]
    rnd, texts = random.Random(4), []
    for link in ("HTTPS://CLIENT.EXAMPLE/A", "/a/?b=1", "#cena", "/a%3Ab", "https://client.example/a::b:c",
                 "MAILTO:a@b.example"):
        texts.append(wt._html("[a](%s)" % link))
    for _ in range(250):
        line = rnd.choice(lines)
        block = line % tuple(rnd.choice(bits) + rnd.choice(["", " ", ". "]) + rnd.choice(bits)
                             for _ in range(line.count("%s")))
        texts += [wt._html(block), "\n\n".join(map(wt._block, wt._tops(wt._html(block))))]
    sent = base64.b64encode(json.dumps(texts).encode()).decode()
    code = ("$t=json_decode(base64_decode('%s'));"
            "echo wp_json_encode(array_values(array_filter($t,fn($x)=>wp_kses_post($x)!==$x)));")
    assert json.loads(php(code % sent)) == []


def test_what_stays_works_on_the_page_as_before():
    """Вставка цела не только в базе: скрипт записи из блоков WordPress не рвет, адрес ролика остается плеером."""
    from echo_api.publishing import wp_text as wt
    script = '<div id="calc"></div>\n<script>\nvar a = 1;\n\nvar b = 2;\n</script>'
    video = "<p>https://client.example/film.mp4</p>"
    old = "<!-- wp:paragraph -->\n" \
          "<p>Мы давно делаем кухни на заказ и шкафы.</p>\n<!-- /wp:paragraph -->\n\n" + script + "\n\n" + video
    new = wt.rewrite(old, LONG + "\n\n## Цена\n\n- раз\n- два\n\n{{вставка 1}}\n\nКонец.").after

    def shown(text):
        sent = base64.b64encode(text.encode()).decode()
        return php("echo apply_filters('the_content',base64_decode('%s'));" % sent)
    for text in (old, new):
        page = shown(text)
        assert script in page and "<video" in page
    assert script not in shown(new.replace("<!-- wp:", "<!-- x:"))  # без блоков скрипт был бы испорчен


def test_staff_edits_an_old_post_by_address_and_brings_it_back(db, plugin, monkeypatch):
    """Этап 1 Issue #1590 целиком: разрешение владельца, адрес, предпросмотр, согласие сотрудника, сверка, возврат."""
    text = '<p>Текст</p><iframe src="https://video.example/1"></iframe><script>var a = 1;</script>'
    slug = "staraya-" + uuid.uuid4().hex[:8]
    post = made_by_admin(post_status="publish", post_name=slug, post_excerpt="Было")
    php("global $wpdb;$wpdb->update($wpdb->posts,array('post_content'=>base64_decode('%s')),array('ID'=>%d));"
        "clean_post_cache(%d);" % (base64.b64encode(text.encode()).decode(), post, post))
    row = "echo md5(serialize(array_diff_key((array)get_post(%d),array_flip(array('post_title','post_modified'," \
          "'post_modified_gmt')))));" % post
    whole, url = php(row), php("echo get_permalink(%d);" % post)
    made_by_admin(post_status="draft", post_name="ch-" + slug)
    made_by_admin(post_status="publish", post_type="page", post_name="str-" + slug)
    cid = make_client(db, slug="old-" + uuid.uuid4().hex[:8], site=STAND)
    owner = AppUser(yandex_uid="o" + slug, yandex_login="o", display_name="В")
    staff = AppUser(yandex_uid="s" + slug, yandex_login="s", display_name="С", platform_role="admin")
    db.add_all([owner, staff])
    db.flush()
    db.add(Membership(user_id=owner.id, client_id=cid, role="owner"))
    db.commit()

    def connect(old):
        creds = creds_of(allow(old=old)[1])
        wpc.connect(db, wpc.Checker(factory), cid, None, STAND, creds.username, creds.app_password,
                    limit=False)

    def site():
        return db.scalar(select(Site).where(Site.client_id == cid))

    def permit():
        se.set_old_permission(db, client_id=cid, site=site(), user_id=owner.id, on=True, version=se.OLD_VERSION,
                              seen=site().url)

    def propose(address=url, field="title", value="Стало"):
        return se.propose(db, client_id=cid, site=site(), user_id=staff.id, url=address, field=field, value=value,
                          editor=se.Editor(factory))

    def act(fn, edit, **kw):
        fn(db, client_id=cid, site=site(), user_id=staff.id, edit_id=edit.id, staff=True, runner=se.InlineRunner(),
           editor=se.Editor(factory), **kw)
        db.expire_all()
        return db.get(SiteEdit, edit.id)

    def code(call, *args, **kw):
        with pytest.raises(se.Refused) as e:
            call(*args, **kw)
        db.rollback()
        return e.value.code

    connect(old=False)
    assert code(propose) == "permission_off"
    permit()
    assert code(propose) == "no_right"  # владелец согласен, но отметки в плагине нет
    connect(old=True)
    assert [code(propose, url.replace(slug, kind + slug)) for kind in ("ch-", "str-", "net-")] == ["post_not_found"] * 3
    assert (code(propose, STAND + "/?p=%d" % post), code(propose, STAND)) == ("query_address", "not_a_post")
    edit = propose()
    assert (edit.post_id, edit.before_value, php("echo get_post(%d)->post_title;" % post)) == (post, "Старая", "Старая")
    # запись изменили между предпросмотром и согласием, дата при этом та же: ничего не пишем
    php("global $wpdb;$wpdb->update($wpdb->posts,array('post_excerpt'=>'Чужое'),array('ID'=>%d));clean_post_cache(%d);"
        % (post, post))
    assert act(se.approve, edit, sha=edit.before_sha).status == "stale"
    assert php("echo get_post(%d)->post_title;" % post) == "Старая"
    php("global $wpdb;$wpdb->update($wpdb->posts,array('post_excerpt'=>'Было'),array('ID'=>%d));clean_post_cache(%d);"
        % (post, post))
    edit = propose()
    edit = act(se.approve, edit, sha=edit.before_sha)
    assert (edit.status, edit.error) == ("verified", None)
    assert php("echo get_post(%d)->post_title;" % post) == "Стало" and php(row) == whole
    edit = act(se.start_rollback, edit)
    assert edit.status == "rolled_back" and php("echo get_post(%d)->post_title;" % post) == "Старая"
    assert php(row) == whole
    brief = propose(field="excerpt", value="Новое описание")
    assert act(se.approve, brief, sha=brief.before_sha).status == "verified"
    assert php("echo get_post(%d)->post_excerpt;" % post) == "Новое описание"
    assert act(se.start_rollback, brief).status == "rolled_back" and php(row) == whole
    # заголовок с разметкой: вернуть его WordPress «Автору» не даст, поэтому и не меняем
    php("global $wpdb;$wpdb->update($wpdb->posts,array('post_title'=>'Кухни<br>лофт'),array('ID'=>%d));"
        "clean_post_cache(%d);" % (post, post))
    assert code(propose) == "has_markup"
    brief = propose(field="excerpt", value="Новое описание")
    assert act(se.approve, brief, sha=brief.before_sha).status == "verified"
    assert act(se.start_rollback, brief).status == "rolled_back"
    assert php("echo get_post(%d)->post_title;" % post) == "Кухни<br>лофт" and php(row) == whole
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 99)
    monkeypatch.setattr(se, "MAX_PER_DAY", 99)
    # этап 2: ссылка в тексте, на страницу этого же сайта
    text = "<p>В цену входят доставка и сборка кухни.</p>" + HARD
    put(post, text)
    whole = php(row)
    goal = "d" + uuid.uuid4().hex[:8]
    page = made_by_admin(post_status="publish", post_type="page", post_name=goal, post_title="Доставка и сборка кухни")
    php("wp_update_post(array('ID'=>%d,'post_password'=>'x'));" % page)  # читатель попал бы на форму пароля
    assert code(propose, field="link", value=STAND + "/%s/" % goal) == "target_protected"
    php("wp_update_post(array('ID'=>%d,'post_password'=>''));" % page)
    edit = propose(field="link", value=STAND + "/%s/" % goal)
    assert (edit.link["words"], edit.link["url"]) == ("доставка и сборка кухни", php("echo get_permalink(%d);" % page))
    edit = act(se.approve, edit, sha=edit.before_sha)
    assert (edit.status, edit.error) == ("verified", None)
    want = text.replace("доставка и сборка кухни", '<a href="%s">доставка и сборка кухни</a>' % edit.link["url"])
    assert text_of(post) == want and want.split("<p>")[1][:40] in httpx.get(url, verify=_ctx()).text
    assert code(propose, field="link", value=STAND + "/%s/" % goal) == "already_linked"
    assert act(se.start_rollback, edit).status == "rolled_back" and text_of(post) == text and php(row) == whole
    # этап 4: новый текст по тому же адресу
    put(post, WEAK)
    whole, was = php(row), se.read_text(db, client_id=cid, site=site(), url=url, editor=se.Editor(factory))
    assert [(i["n"], i["must"]) for i in was["inserts"]] == [(1, True), (2, True), (3, False), (4, True), (5, True)]
    edit = propose(field="text", value=LONG + "\n\n{{вставка 4}}\n\nКонец.")
    seen = se.text_view(db, cid, site(), edit.id, staff=True)
    assert seen["before"] == was["blocks"] and seen["after"][-2]["text"] == "Конец." and len(seen["moved"]) == 3
    assert text_of(post) == WEAK
    edit = act(se.approve, edit, sha=edit.before_sha)
    assert (edit.status, edit.error, text_of(post)) == ("verified", None, edit.body["after"])
    page = httpx.get(url, verify=_ctx()).text
    assert "Кухню выбирают в три шага" in page and all(x in page for x in ("video.example/1", "send(this)", "calc("))
    edit = act(se.start_rollback, edit)
    assert (edit.status, text_of(post), php(row)) == ("rolled_back", WEAK, whole)


class Visitor:
    """Что видит посетитель стенда (live_page): защита от SSRF адрес 127.0.0.1 не пускает."""

    def __init__(self, hosts=()):
        pass

    def get(self, address, limit, follow=True):
        r = httpx.get(address, verify=_ctx(), follow_redirects=follow, timeout=30)
        return SimpleNamespace(status=r.status_code, url=str(r.url), text=r.text, headers=list(r.headers.items()))


@pytest.fixture
def open_to_search():
    """Стенд закрыт от поиска, а на закрытую страницу мы не ведем."""
    php("update_option('blog_public','1');")
    yield
    php("update_option('blog_public','0');")


def test_similar_old_post_leads_to_the_strong_one_and_trash_gives_it_back(db, plugin, open_to_search, monkeypatch):
    """Этапы 5 и 6 Issue #1590 целиком: адрес ведет на другую статью, корзина с возвратом, до байта прежнее."""
    monkeypatch.setattr(se, "MAX_PROPOSALS_PER_HOUR", 99)
    monkeypatch.setattr(se, "MAX_PER_DAY", 99)
    mark = uuid.uuid4().hex[:8]
    weak, strong, third = (made_by_admin(post_status="publish", post_name=n + mark, post_title=t, post_excerpt="Кратко",
                                         post_date="2024-03-0%d 10:00:00" % (i + 1)) for i, (n, t) in enumerate((
                                             ("slab-", "Слабая & старая"), ("silna-", "Сильная"), ("tret-", "Третья"))))
    text = ('<h2>Цены</h2><p>Кухни &amp; шкафы.</p><iframe src="https://video.example/1"></iframe>'
            '<script>var a = 1;</script>')
    put(weak, text)
    comment = int(php("echo wp_insert_comment(array('comment_post_ID'=>%d,'comment_content'=>'Отзыв',"
                      "'comment_approved'=>1));" % weak))
    row = "echo md5(serialize((array)get_post(%d)).get_comment(%d)->comment_approved);" % (weak, comment)
    whole = php(row)
    url, goal, other = (php("echo get_permalink(%d);" % p) for p in (weak, strong, third))
    cid = make_client(db, slug="ret-" + mark, site=STAND)
    owner = AppUser(yandex_uid="o" + mark, yandex_login="o", display_name="В")
    staff = AppUser(yandex_uid="s" + mark, yandex_login="s", display_name="С", platform_role="admin")
    db.add_all([owner, staff])
    db.flush()
    db.add(Membership(user_id=owner.id, client_id=cid, role="owner"))
    db.commit()
    creds = creds_of(allow(old=True)[1])
    wpc.connect(db, wpc.Checker(factory), cid, None, STAND, creds.username, creds.app_password, limit=False)
    editor = se.Editor(factory, Visitor)

    def site():
        return db.scalar(select(Site).where(Site.client_id == cid))

    def propose(address=url, field="merge", value=goal):
        return se.propose(db, client_id=cid, site=site(), user_id=staff.id, url=address, field=field, value=value,
                          editor=editor)

    def act(fn, edit, **kw):
        fn(db, client_id=cid, site=site(), user_id=staff.id, edit_id=edit.id, staff=True, runner=se.InlineRunner(),
           editor=editor, **({"sha": edit.before_sha} if fn is se.approve else {}), **kw)
        db.expire_all()
        return db.get(SiteEdit, edit.id)

    def code(call, *args, **kw):
        with pytest.raises(se.Refused) as e:
            call(*args, **kw)
        db.rollback()
        return e.value.code

    def visit(address, **kw):
        return httpx.get(address, verify=_ctx(), timeout=30, **kw)

    def raw(do, post=weak, **ask):
        ask = {"do": do, "content": hashlib.sha256(text_of(post).encode()).hexdigest(), **ask}
        return httpx.post(STAND + "/wp-json/echo-ai-connect/v1/retire/%d" % post, json=ask, verify=_ctx(), timeout=30,
                          auth=(creds.username, creds.app_password))

    assert wpc.get(db, cid).can_retire is True
    edit = propose()
    assert (edit.before_value, edit.after_value) == ("Статья «Слабая & старая», слов: 3", "Адрес ведет на «Сильная»")
    assert edit.retire["headings"] == ["Цены"] and visit(url).status_code == 200 and php(row) == whole
    edit = act(se.approve, edit)
    assert (edit.status, edit.error) == ("verified", None)
    gone = visit(url + "?utm_source=vk&x=1")
    assert (gone.status_code, gone.headers["location"]) == (301, goal + "?utm_source=vk")
    assert visit(url).headers["location"] == goal and "max-age=3600" in visit(url).headers["cache-control"]
    assert "Сильная" in visit(url, follow_redirects=True).text and php(row) == whole
    # переход отменил другой плагин: открылась сама статья, и срок хранения переадресации к ней не пристал
    php("wp_mkdir_p(WPMU_PLUGIN_DIR);file_put_contents(WPMU_PLUGIN_DIR.'/echo-stay.php',"
        "'<?php add_filter(\"wp_redirect\",\"__return_false\");');")
    try:
        stays = visit(url)
        assert stays.status_code == 200 and "max-age" not in stays.headers.get("cache-control", "")
    finally:
        php("unlink(WPMU_PLUGIN_DIR.'/echo-stay.php');")
    # статья осталась в базе, но в списках сайта ее нет; администратор видит, куда она ведет
    for page in ("/?s=" + "Слабая", "/feed/", "/wp-sitemap-posts-post-1.xml"):
        assert "slab-" + mark not in visit(STAND + page).text, page
    assert "silna-" + mark in visit(STAND + "/wp-sitemap-posts-post-1.xml").text
    assert "Сильная" in php("echo implode(' ',apply_filters('display_post_states',array(),get_post(%d)));" % weak)
    # цепочек нет ни в одну сторону, ушедшую не правим
    assert code(propose) == "retired" and code(propose, field="title", value="Новый") == "retired"
    assert code(propose, goal, value=other) == "is_target"
    assert code(propose, goal, field="trash", value="") == "is_target"
    assert code(propose, other, value=url) == "target_retired"
    assert raw("move", to=third).status_code == 409 and raw("move", strong, to=third).status_code == 422
    assert raw("trash").status_code == 409 and raw("trash", strong).status_code == 422
    # цель закрыли: читатель видит прежнюю статью, а не форму пароля
    php("wp_update_post(array('ID'=>%d,'post_password'=>'x'));" % strong)
    assert visit(url).status_code == 200
    php("wp_update_post(array('ID'=>%d,'post_password'=>''));" % strong)
    assert visit(url).status_code == 301
    edit = act(se.start_rollback, edit)
    assert (edit.status, edit.error, visit(url).status_code, php(row)) == ("rolled_back", None, 200, whole)
    assert "slab-" + mark in visit(STAND + "/wp-sitemap-posts-post-1.xml").text

    # этап 6: корзина
    php("stick_post(%d);" % weak)
    edit = propose(field="trash", value="")
    assert code(act, se.approve, edit) == "confirm_needed" and visit(url).status_code == 200
    edit = act(se.approve, edit, confirm=True)
    assert (edit.status, edit.error, visit(url).status_code) == ("verified", None, 404)
    assert php("echo get_post(%d)->post_status;" % weak) == "trash" and text_of(weak) == text
    clean = ("global $wpdb;$wpdb->query(\"UPDATE $wpdb->postmeta SET meta_value=1 "
             "WHERE meta_key='_wp_trash_meta_time'\");wp_scheduled_delete();")
    php(clean)  # ежедневная уборка WordPress удаляет из корзины насовсем: нашу статью не трогает
    assert php("echo get_post(%d)->post_status;" % weak) == "trash"
    # прежний адрес заняли: возвращать под другим не станем
    thief = made_by_admin(post_status="publish", post_name="slab-" + mark)
    edit = act(se.start_rollback, edit)
    assert (edit.status, edit.error) == ("verified", "address_taken")
    php("wp_delete_post(%d,true);" % thief)
    monkeypatch.setattr(se, "MAX_ROLLBACKS_PER_EDIT", 9)
    edit = act(se.start_rollback, edit)
    assert (edit.status, edit.error, visit(url).status_code, php(row)) == ("rolled_back", None, 200, whole)
    assert php("echo count(get_post_meta(%d,'_echo_ai_connect_trashed')),(int)is_sticky(%d);" % (weak, weak)) == "01"

    # запрос оборвался сразу после корзины: даты удаления все равно нет
    php("wp_mkdir_p(WPMU_PLUGIN_DIR);file_put_contents(WPMU_PLUGIN_DIR.'/echo-break.php',"
        "'<?php add_action(\"trashed_post\",function(){exit(1);});');")
    try:
        assert raw("trash").text == ""
    finally:
        php("unlink(WPMU_PLUGIN_DIR.'/echo-break.php');")
    php(clean)
    assert php("echo get_post(%d)->post_status;" % weak) == "trash" and raw("trash", undo=True).status_code == 200
    assert php(row) == whole
    # адрес, который и до корзины кончался на __trashed, WordPress не меняет: статья возвращается
    php("wp_update_post(array('ID'=>%d,'post_name'=>'x-%s__trashed'));" % (third, mark))
    assert raw("trash", third).json()["free"] is True and raw("trash", third, undo=True).json()["status"] == "publish"
    # статью удалил сам клиент: сильная снова свободна
    assert raw("move", third, to=strong).status_code == 200 and raw("trash", strong).status_code == 422
    php("wp_delete_post(%d,true);" % third)
    assert raw("trash", strong).status_code == 200 and raw("trash", strong, undo=True).status_code == 200

    # в корзину убрал человек: достать ее нельзя, как и убрать обычными путями
    php("wp_trash_post(%d);" % weak)
    assert raw("trash", undo=True).status_code == 403
    php("wp_untrash_post(%d);wp_publish_post(%d);" % (weak, weak))
    assert rest(creds, "DELETE", "/posts/%d" % weak).status_code == 403
    assert rest(creds, "POST", "/posts/%d" % weak, json={"status": "trash"}).status_code in (200, 400, 403)
    assert php("echo get_post(%d)->post_status;" % weak) == "publish"
    ours = int(php(OURS + "echo wp_insert_post(array('post_title'=>'Echo','post_content'=>'x','post_status'=>'publish',"
                          "'post_author'=>$u->ID));"))
    assert raw("trash", ours).status_code == 403 and raw("move", ours, to=strong).status_code == 403
    php("foreach(echo_ai_connect_marked() as $u)$u->remove_cap('echo_ai_connect_retire');")  # отметка прежнего плагина
    assert raw("trash").status_code == 403 and raw("move", to=strong).status_code == 403
    with factory(creds) as a:
        assert a.check_access().can_retire is False and a.retire_state(weak) is None


def test_weak_post_is_improved_without_a_person_and_brought_back(db, plugin, monkeypatch):
    """Issue #1605: от задания до нового `<title>` на настоящей странице, потом числа хуже и возврат. Текст прежний."""
    monkeypatch.setattr(page_improve, "TEXT_MIN", 50)
    text = "<p>Ширина шкафа 60 см, глубина 56 см: измерьте стену и выберите «кухню» по плану.</p>" + HARD
    slug = "slabaya-" + uuid.uuid4().hex[:8]
    post = made_by_admin(post_status="publish", post_name=slug, post_title="Кухни & шкафы")
    put(post, text)
    url = php("echo get_permalink(%d);" % post)
    cid = make_client(db, slug="imp-" + uuid.uuid4().hex[:8], site=STAND)
    owner = AppUser(yandex_uid="i" + slug, yandex_login="i", display_name="В")
    db.add(owner)
    db.flush()
    db.add(Membership(user_id=owner.id, client_id=cid, role="owner"))
    db.add(PageWatch(client_id=cid, enabled=True))
    db.add(PageWatchPage(client_id=cid, url=url, bucket="indexed", inspected_at=now()))
    db.commit()
    creds = creds_of(allow(old=True)[1])
    wpc.connect(db, wpc.Checker(factory), cid, None, STAND, creds.username, creds.app_password, limit=False)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    se.set_old_permission(db, client_id=cid, site=site, user_id=owner.id, on=True,
                          version=se.OLD_VERSION, seen=site.url)

    deps = improve_wp.Deps(se.Editor(factory), se.InlineRunner(),
                           lambda address: live_page.head(address, fetcher_factory=Visitor))

    def numbers(shows, clicks, since):
        first = (now() - timedelta(days=since)).date()
        db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(
            numbers_from=first, numbers_to=first + timedelta(days=27)))
        db.execute(update(PageWatchPage).where(PageWatchPage.client_id == cid).values(
            impressions=shows, clicks=clicks, position=5.0))
        db.commit()

    def step():
        db.rollback()
        db.execute(update(PageImprove).where(PageImprove.client_id == cid).values(next_at=None))
        db.commit()
        page_improve.one_site(db, cid, wp=deps)
        db.rollback()
        db.expire_all()
        return db.scalar(select(PageImprove).where(PageImprove.client_id == cid))

    def title():
        return html.unescape(php("echo get_post(%d)->post_title;" % post))  # «Автору» WordPress пишет & как &amp;

    old, new = title(), "Кухни & шкафы: ширина 60 см - «кухня» по плану"
    numbers(1000, 5, 31)
    row = step()
    assert (row.status, row.reason, row.before_title) == ("asked", None, "Кухни & шкафы")
    task = page_improve.tasks(db, cid)[0]
    assert task["text"].startswith("Ширина шкафа 60 см") and "script" not in task["text"]
    assert page_improve.accept(db, cid, [{"id": task["id"], "title": new, "description": None,
                                          "sensitive": False}]) == {"ready": 1}
    assert step().status == "applying"
    assert step().status == "watching"
    assert title() != old and text_of(post) == text
    db.execute(update(PageImprove).where(PageImprove.client_id == cid).values(
        applied_at=now() - timedelta(days=40), asked_at=now() - timedelta(days=41)))
    db.commit()
    numbers(1000, 0, 28)
    step()
    row = step()
    assert (row.status, row.result, row.reason) == ("done", "worse", "returned")
    assert title() == old and text_of(post) == text


def shown(post):
    r = httpx.get(php("echo get_permalink(%d);" % post).strip(), verify=_ctx(), timeout=30)
    assert r.status_code == 200 and "echo-ai-connect: description" not in r.text
    head, body = r.text.split("</head>", 1)
    assert "<h1>" in body and r.text.rstrip().endswith("</html>")
    return [html.unescape(x) for x in re.findall(r'<meta name="description" content="([^"]*)"', head)]


def test_our_post_gets_a_description_only_when_the_page_has_none(plugin, tmp_path):
    """Замечание 59 (Issue #1206): без SEO-плагина отрывок нашей записи виден поиску, второго описания не бывает."""
    creds = creds_of(allow()[1])
    text = 'Размеры & цены: "кухня" <5 м'

    def post(**fields):
        r = rest(creds, "POST", "/posts", json={"title": "Кухня", "content": "Текст", "status": "publish", **fields})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    ours = post(excerpt=text)
    assert shown(ours) == [text]
    assert shown(post(excerpt="")) == [] and shown(post(excerpt=text, password="x")) == []
    assert shown(made_by_admin(post_status="publish", post_excerpt="Чужая")) == []
    assert '<meta name="description"' not in home()
    # описание выводит плагин через wp_head или тема прямо в шаблоне после него. Каждый раз новые файлы: PHP стенда
    # помнит прежний текст файла две секунды
    mu = Path(WWW, "wp-content/mu-plugins")
    mu.mkdir(exist_ok=True)
    line = "echo '<meta name=\"description\" content=\"Другое\">';"
    theme = Path(WWW, "wp-content/themes/echo-stand/index.php").read_text("utf-8")
    template = tmp_path / "single.php"
    template.write_text(theme.replace("</head>", "<?php %s ?></head>" % line), "utf-8")
    for code in ("add_action('wp_head', function () { %s }, 99);" % line,
                 "add_filter('template_include', function () { return '%s'; });" % template):
        other = mu / ("echo-stand-%s.php" % uuid.uuid4().hex)
        try:
            other.write_text("<?php " + code, "utf-8")
            assert shown(ours) == ["Другое"]
        finally:
            other.unlink()
    # плагин сжатия забирает страницу в самом конце: описание в ней уже есть
    other = mu / ("echo-stand-%s.php" % uuid.uuid4().hex)
    try:
        other.write_text("<?php add_action('template_redirect', 'ob_start', 0, 0);"
                         "add_action('shutdown', function () { echo ob_get_clean(); }, 0);", "utf-8")
        assert shown(ours) == [text]
    finally:
        other.unlink()
    assert shown(ours) == [text]
    php("deactivate_plugins('echo-ai-connect/echo-ai-connect.php');")
    assert shown(ours) == []


def test_article_of_the_publisher_reaches_search_with_its_description(db, plugin):
    """Замечание 59 целиком: настоящий публикатор, доступ от кнопки «Разрешить», живая страница."""
    creds = creds_of(allow()[1])
    cid = make_client(db, slug="desc-" + uuid.uuid4().hex[:8], site=STAND)
    wpc.connect(db, wpc.Checker(factory), cid, None, STAND, creds.username, creds.app_password, limit=False)
    aid = new_article(db, cid, slug="e2e-" + uuid.uuid4().hex[:10])
    text = 'Тег <title> & "заголовок": размер <5 слов'
    db.get(Article, aid).meta_description = text
    db.commit()
    run_publisher()
    row = pub(db, aid)
    assert row.status == "published", (row.status, row.last_reason)
    assert shown(int(row.external_id)) == [text]


def marked(post):
    """Разметка статьи на живой странице записи и страница целиком; ее же видит counter_reading."""
    page = httpx.get(php("echo get_permalink(%d);" % post).strip(), verify=_ctx(), timeout=30).text
    assert "echo-ai-connect: " not in page and page.rstrip().endswith("</html>")
    found = re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL)
    return [json.loads(x) for x in found], page


@pytest.fixture(params=["php", "blocks"])
def theme(request):
    """Тема стенда и такая же из блоков: у них WordPress выводит текст записи разными путями."""
    if request.param == "php":
        yield
        return
    made = Path(WWW, "wp-content/themes/echo-stand-blocks")
    try:
        (made / "templates").mkdir(parents=True, exist_ok=True)
        (made / "style.css").write_text("/*\nTheme Name: Echo stand blocks\n*/", "utf-8")
        for name in ("index", "single"):
            (made / "templates" / (name + ".html")).write_text(
                "<!-- wp:post-title /-->\n<!-- wp:post-content /-->\n<!-- wp:paragraph --><p>Подвал</p>"
                "<!-- /wp:paragraph -->", "utf-8")
        php("switch_theme('echo-stand-blocks');")
        yield
    finally:
        php("switch_theme('echo-stand');")
        shutil.rmtree(made, ignore_errors=True)


def test_our_post_gets_article_markup_only_when_the_page_has_none(plugin, theme):
    """Issue #2234: без разметки статьи Метрика не считает чтение. Обычная тема и тема из блоков."""
    creds = creds_of(allow()[1])
    r = rest(creds, "POST", "/posts", json={"title": 'Кухня & «час» <5 м', "content": "<p>Последний абзац.</p>",
                                            "status": "publish", "excerpt": "Коротко </script> о кухне"})
    assert r.status_code == 201, r.text
    ours = r.json()["id"]
    php("update_option('blogname', 'Кухни «Вега»');")
    [found], page = marked(ours)
    assert (found["@type"], found["headline"]) == ("BlogPosting", "Кухня & «час» <5 м")
    assert found["@id"] == found["url"] == php("echo get_permalink(%d);" % ours).strip()
    assert found["author"]["name"] == found["publisher"]["name"] == "Кухни «Вега»"
    assert re.fullmatch(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", found["datePublished"])
    assert re.search(r"Последний абзац\.</p>\s*<script type=.application/ld", page)  # в блоке текста статьи
    assert counter_reading.markup(page) == (counter_reading.JSON_LD,)
    assert marked(made_by_admin(post_status="publish", post_excerpt="Чужая"))[0] == []
    mu = Path(WWW, "wp-content/mu-plugins")
    mu.mkdir(exist_ok=True)
    for code, kind in (
            ("add_action('wp_footer', function () { echo '<script type=\"application/ld+json\">"
             "{\"@graph\":[{\"@type\":\"Article\"}]}</script>'; });", "json_ld"),
            ("add_action('wp_footer', function () { echo '<div itemscope itemtype=\"https://schema.org/Article\">"
             "</div>'; });", "microdata")):
        other = mu / ("echo-stand-%s.php" % uuid.uuid4().hex)
        try:
            other.write_text("<?php " + code, "utf-8")
            left, page = marked(ours)
            assert all("headline" not in x for x in left) and counter_reading.markup(page) == (kind,)
        finally:
            other.unlink()
    php("deactivate_plugins('echo-ai-connect/echo-ai-connect.php');")
    assert marked(ours)[0] == []


DZEN_POST = """<!-- echo-ai:key --><p>Начало про фасады &amp; кромку. Закажите замер в «Кухнях Ромашке».</p>
<h2 id="a">Шаги</h2><ul><li>Замерьте <strong>стену</strong>.</li><li>Позвоните нам.</li></ul>
<table><thead><tr><th>Материал</th><th>Цена</th><th>Срок</th></tr></thead>
<tbody><tr><td><p>МДФ</p></td><td>низкая</td><td>5 лет</td></tr></tbody></table>
<p>Смотрите <a class="x" href="/uslugi/" onclick="alert(1)">услуги</a>, <a href="#a">выше</a>,
<a href="javascript:alert(1)">тут</a> ]]> конец.</p>
<h2>Заявка</h2><p>Оставьте заявку <a href="https://127.0.0.1:8443/uslugi/">на сайте</a>.</p>
<script>alert(2)</script><iframe src="https://evil.example"></iframe>"""


def test_dzen_feed_has_only_our_published_posts(plugin):
    """Issue #1928: лента на домене клиента, чужие записи, черновики и записи с паролем в нее не попадают."""
    make_posts = """
        update_option('blog_public', '1'); update_option('blogname', 'ООО «Кухни Ромашка»');
        $u = echo_ai_connect_author();
        $add = function ($title, $author, $more = array()) {
            return wp_insert_post(wp_slash($more + array(
            'post_title' => $title, 'post_name' => 'dz-' . md5($title),
            'post_status' => 'publish', 'post_author' => $author,
            'post_excerpt' => 'Кратко < 160',
            'post_content' => '<p>Текст.</p>'))); };
        $made = array($add('Наша & первая', $u->ID, array('post_content' => %s)), $add('Наша вторая', $u->ID),
            $add('Чужая', 1), $add('Черновик', $u->ID, array('post_status' => 'draft')),
            $add('Пароль', $u->ID, array('post_password' => 'x')),
            $add('Будущая', $u->ID, array('post_status' => 'future',
                'post_date' => '2030-01-01 00:00:00',
                'post_date_gmt' => '2030-01-01 00:00:00')));
        echo wp_json_encode($made);""" % json.dumps(DZEN_POST, ensure_ascii=False).replace("$", "\\$")
    assert httpx.get(STAND + "/dzen.xml", verify=_ctx(), timeout=30).status_code == 404  # записей Echo AI еще нет
    ids = json.loads(php(make_posts))
    try:
        for path in ("/dzen.xml", "/?echo_dzen=1"):
            r = httpx.get(STAND + path, verify=_ctx(), timeout=30)
            assert r.status_code == 200 and r.headers["content-type"].startswith("application/rss+xml")
            assert dzen_feed.read(r.text, "127.0.0.1", now()) == {"state": "ok", "items": 2, "recent": 2, "bad": 0}
        root = ElementTree.fromstring(r.text)
        assert {i.findtext("title") for i in root.iter("item")} == {"Наша & первая", "Наша вторая"}
        assert root.findtext("./channel/title") == "Блог ООО «Кухни Ромашка»"
        first = next(i for i in root.iter("item") if "первая" in i.findtext("title"))
        assert [c.text for c in first.findall("category")] == ["format-article", "noindex"]
        assert first.findtext("description") == "Кратко < 160" and first.findtext("link").startswith(STAND + "/")
        image = first.find("enclosure").get("url")
        picture = httpx.get(image, verify=_ctx(), timeout=30)
        assert picture.status_code == 200 and int.from_bytes(picture.content[16:20]) >= 700
        body = first.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
        body = body.split("</figure>\n", 1)[1].split("<p>Источник", 1)[0]
        assert body.replace(",\n", ", ").replace("\n", "") == (
            "<p>Начало про фасады &amp; кромку.</p><h2>Шаги</h2><ul><li>Замерьте <b>стену</b>.</li></ul>"
            "<ul><li><b>МДФ</b>. Цена: низкая; Срок: 5 лет</li></ul>"
            f'<p>Смотрите <a href="{STAND}/uslugi/">услуги</a>, выше, тут ]]&gt; конец.</p>')
        closed = Path(PLUGINS) / "closed.php"  # «сайт на ремонте»: закрывает все страницы, значит и ленту
        closed.write_text("<?php /* Plugin Name: Closed */ add_action('template_redirect', function(){"
                          "status_header(503);exit;});")
        try:
            php("activate_plugin('closed.php');")
            for path in ("/", "/dzen.xml", "/?echo_dzen=1"):
                assert httpx.get(STAND + path, verify=_ctx(), timeout=30).status_code == 503
        finally:
            php("deactivate_plugins('closed.php');")
            closed.unlink()
        php("update_option('blog_public', '0');")
        assert httpx.get(STAND + "/dzen.xml", verify=_ctx(), timeout=30).status_code == 404
    finally:
        php("foreach(%s as $id)wp_delete_post($id,true);update_option('blog_public','0');" % json.dumps(ids))


def test_offer_is_on_the_site_but_not_in_dzen(db, plugin):
    """Issue #2171: страница под отрасль вышла публикатором, на сайте она целиком, в ленте ее нет."""
    creds = creds_of(allow()[1])
    cid = make_client(db, slug="offer-" + uuid.uuid4().hex[:8], site=STAND)
    wpc.connect(db, wpc.Checker(factory), cid, None, STAND, creds.username, creds.app_password, limit=False)
    slug = "e2e-" + uuid.uuid4().hex[:10]
    aid = new_article(db, cid, slug=slug)
    db.get(Article, aid).segment = "Клиники"
    db.commit()
    php("update_option('blog_public','1');")
    try:
        run_publisher()
        db.expire_all()
        row = pub(db, aid)
        assert row.status == "published", (row.status, row.last_reason)
        page = httpx.get(row.url, verify=_ctx(), timeout=30, follow_redirects=True).text
        assert re.search(r"<p>[^<]+", db.get(Article, aid).html)[0] in page and "echo-podpis" in page
        assert not re.search(r"<p>(?:\s|<!--.*?-->)*<br", page)  # между комментариями нет пустой строки
        assert httpx.get(STAND + "/dzen.xml", verify=_ctx(), timeout=30).status_code == 404  # других записей нет
        # та же запись без наших комментариев в ленту попала бы: ее держат они
        php("$p=get_page_by_path('%s',OBJECT,'post');wp_update_post(array('ID'=>$p->ID,'post_content'=>"
            "str_replace('echo-podpis','x',$p->post_content)));" % slug)
        assert slug in httpx.get(STAND + "/dzen.xml", verify=_ctx(), timeout=30).text
    finally:
        php("update_option('blog_public','0');foreach(get_posts(array('author'=>echo_ai_connect_author()->ID,"
            "'numberposts'=>-1,'post_status'=>'any')) as $p)wp_delete_post($p->ID,true);")


@pytest.mark.parametrize("old_plugin", [False, True])
def test_signatures_of_the_site_and_dzen_do_not_mix(db, plugin, monkeypatch, old_plugin):
    """Issue #1954: статья вышла публикатором под ролью «Автор»; на странице подпись сайта, в ленте подпись Дзена."""
    creds = creds_of(allow()[1])
    cid = make_client(db, slug="sign-" + uuid.uuid4().hex[:8], site=STAND)
    wpc.connect(db, wpc.Checker(factory), cid, None, STAND, creds.username, creds.app_password, limit=False)
    db.get(Client, cid).dzen_url = "https://dzen.ru/kuhni"
    ours, zen = "Закажите замер & консультацию: 127.0.0.1", 'Больше "советов" -- на kuhni.ru/a_b & рядом'
    for channel, said in (("site", ours), ("dzen", zen)):
        post_calls.put(db, cid, None, channel, said, user_id=None, now=now(), every=1)
    db.commit()
    monkeypatch.setattr(page_call, "feed", lambda *a: "plugin")  # Дзен принял ленту
    if old_plugin:
        main = Path(PLUGINS) / "echo-ai-connect/echo-ai-connect.php"
        main.write_text(main.read_text().replace("'hides_call' => true,", ""))
    aid = new_article(db, cid, slug="e2e-" + uuid.uuid4().hex[:10])
    php("update_option('blog_public','1');")
    try:
        run_publisher()
        db.expire_all()
        row = pub(db, aid)
        assert row.status == "published", (row.status, row.last_reason)
        assert (row.call_text, row.feed_call_text) == (None if old_plugin else ours, zen)
        page = httpx.get(row.url, verify=_ctx(), timeout=30, follow_redirects=True).text
        seen = re.sub(r"<!--.*?-->", "", page, flags=re.S)
        assert ("Закажите замер" in page) is not old_plugin and "советов" not in seen
        feed = ElementTree.fromstring(httpx.get(STAND + "/dzen.xml", verify=_ctx(), timeout=30).text)
        [body] = [i.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") for i in feed.iter("item")]
        assert "Закажите замер" not in body and "echo-podpis" not in body and "echo-dzen" not in body
        assert ('Больше &quot;советов&quot; — на <a href="https://kuhni.ru/a_b">kuhni.ru/a_b</a> &amp; рядом</p>'
                in body.split("Источник")[0])
    finally:
        php("update_option('blog_public','0');foreach(get_posts(array('author'=>echo_ai_connect_author()->ID,"
            "'numberposts'=>-1,'post_status'=>'any')) as $p)wp_delete_post($p->ID,true);")
