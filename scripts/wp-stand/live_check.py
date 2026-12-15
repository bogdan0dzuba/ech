#!/usr/bin/env python3
"""Живая проверка WordPressAdapter на тестовом WordPress (Issue #367, решения 76, 91, 92).

Запуск (из корня репозитория, после scripts/wp-stand/setup.sh): PYTHONPATH=app python3 scripts/wp-stand/live_check.py
Читает доступы из файла WP_STAND_CREDS (по умолчанию /tmp/wpstand/creds.json, права 0600; значения не печатаются).
Адрес стенда WP_STAND_URL (по умолчанию http://127.0.0.1:8088, только http и только localhost: allow_local).
Не ходит на боевые сайты: адрес не из localhost отклоняется. Ничего, кроме тестового WordPress, не меняет.
Итог: строка PASS/FAIL на проверку и код возврата 0 только если все прошли.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from echo_api.publishing.mdrender import render_markdown
from echo_api.publishing.base import AMBIGUOUS, FOUND, NOT_FOUND, ArticlePayload, ReconcileError, ReconcileTooEarly
from echo_api.publishing.wordpress import WordPressAdapter, WordPressCredentials

URL = os.environ.get("WP_STAND_URL", "http://127.0.0.1:8088")
CREDS = os.environ.get("WP_STAND_CREDS", "/tmp/wpstand/creds.json")
SECRET = b"stand-only-secret-0123456789abcdef-0123"
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + detail) if (detail and not cond) else ""))


def adapter(login, secret):
    return WordPressAdapter(WordPressCredentials(URL, login, secret), marker_secret=SECRET, allow_local=True)


def main():
    if urlsplit(URL).hostname not in ("127.0.0.1", "localhost"):
        sys.exit("WP_STAND_URL: только localhost, боевые сайты не проверяются")
    with open(CREDS, encoding="utf-8") as f:
        pw = json.load(f)
    run = datetime.now(timezone.utc).strftime("%H%M%S")
    old = datetime.now(timezone.utc) - timedelta(hours=1)

    # 1. Доступ: Автор принимается, Редактор и администратор нет (решение 76), неверный пароль нет
    with adapter("author_test", pw["author_test"]) as a:
        r = a.check_access()
        check("доступ Автора принят, публикация да, сверка нет", r.ok and r.can_publish and not r.can_reconcile, repr(r))
        kind, uuid = a.introspect()
        check("introspect: вход паролем приложения", kind == "app_password" and uuid, kind)
    with adapter("editor_test", pw["editor_test"]) as a:
        r = a.check_access()
        check("Редактор отклонен (unfiltered_html)", (not r.ok) and r.problem == "excessive_rights" and "unfiltered_html" in r.excessive_caps, repr(r))
    with adapter("admin_test", pw["admin_test"]) as a:
        r = a.check_access()
        check("администратор отклонен", (not r.ok) and r.problem == "excessive_rights", repr(r))
    with adapter("author_test", "aaaa bbbb cccc dddd eeee ffff") as a:
        r = a.check_access()
        # WordPress 6.4.3 на стенде отвечает на неверный пароль тем же rest_not_logged_in, что и на срезанный заголовок
        # Authorization: адаптер сообщает not_logged_in, а не credentials (код адаптера считает их разными, проверить на другой версии)
        check("неверный пароль не принимается (credentials или not_logged_in)", (not r.ok) and r.problem in ("credentials", "not_logged_in"), repr(r))
        print("ИНФО неверный пароль на этом WordPress: problem=%s" % r.problem)
    with adapter("author_test", pw["author_test"]) as a:
        a_site_down = WordPressAdapter(WordPressCredentials("http://127.0.0.1:9", "x", pw["author_test"]), marker_secret=SECRET, allow_local=True)
        check("сайт недоступен: network", a_site_down.check_access().problem == "network")
        a_site_down.close()

    # 2. Публикация статьи из репозитория: HTML проходит фильтр kses роли Автор без потерь
    src = open("content/echo-ai/updates/guides/ai-visibility.md", encoding="utf-8").read().split("---", 2)[2]
    html = render_markdown(src)
    art = ArticlePayload("echo-1-%s" % run, "stand-ai-visibility-%s" % run, "Видимость в ответах нейросетей (стенд)", html, "Проверочная статья")
    with adapter("author_test", pw["author_test"]) as a:
        pub = a.publish(art)
        check("статья опубликована", pub.remote_status == "publish" and pub.url.startswith(URL), repr(pub))
        page = httpx.get(pub.url, timeout=20, follow_redirects=False)
        check("страница открывается 200", page.status_code == 200, str(page.status_code))
        import re
        visible = re.sub(r"<!--.*?-->", "", page.text, flags=re.S)
        check("маркер идемпотентности только HTML-комментарий, в видимом тексте его нет", "ref:" in page.text and "ref:" not in visible and "echo-1-" not in page.text)
        if re.search(r"<p>\s*<!-- ref:[0-9a-f]+ -->\s*</p>", page.text):
            print("ИНФО wpautop оборачивает маркер в пустой <p></p> (поля темы могут дать лишний отступ)")
        check("noindex на время тестов (blog_public=0)", "noindex" in page.text.lower())
        raw = httpx.get(URL + "/wp-json/wp/v2/posts/%s" % pub.external_id, params={"context": "edit"},
                        auth=("author_test", pw["author_test"].replace(" ", "")), timeout=20).json()
        stored = raw["content"]["raw"]
        lost = [t for t in ("<h2", "<ul", "<li", "<a ", "<strong") if t in html and t not in stored]
        check("kses не вырезал теги статьи (Автор)", not lost, "потеряно: %s" % lost)
        # элементы, которые нужны статьям (таблица, якоря заголовков, код, цитата, ссылка): kses роли Автор их не режет
        rich = ('<h2 id="tablitsa">Таблица</h2><table><thead><tr><th>Показатель</th><th>Значение</th></tr></thead>'
                '<tbody><tr><td>Строка</td><td>1</td></tr></tbody></table><blockquote><p>Цитата</p></blockquote>'
                '<pre><code>код</code></pre><p><a href="https://example.com/page" rel="nofollow">ссылка</a> <em>курсив</em></p>'
                '<ol><li>раз</li></ol><h3 id="podrazdel">Подраздел</h3>')
        p2 = a.publish(ArticlePayload("echo-1-r%s" % run, "stand-rich-%s" % run, "Таблица и разметка", rich))
        raw2 = httpx.get(URL + "/wp-json/wp/v2/posts/%s" % p2.external_id, params={"context": "edit"},
                         auth=("author_test", pw["author_test"].replace(" ", "")), timeout=20).json()["content"]["raw"]
        lost2 = [t for t in ('id="tablitsa"', "<table", "<thead", "<th>", "<td>", "<blockquote", "<pre", "<code", 'href="https://example.com/page"',
                             'rel="nofollow"', "<em>", "<ol>", 'id="podrazdel"') if t not in raw2]
        check("kses сохранил таблицу, якоря, код, цитату, ссылку (Автор)", not lost2, "потеряно: %s" % lost2)
        check("заголовок и slug сохранены", raw["title"]["raw"] == art.title and raw["slug"] == art.slug)
        # 3. Сверка: Автор не может (нет edit_others_posts), срок ожидания соблюдается
        try:
            a.reconcile(art.key, art.slug, attempt_started_at=old)
            check("сверка Автором отказывает", False)
        except ReconcileError as e:
            check("сверка Автором отказывает именно из-за прав", (not isinstance(e, ReconcileTooEarly)) and "права ниже" in str(e), str(e))
        try:
            a.reconcile(art.key, art.slug, attempt_started_at=datetime.now(timezone.utc))
            check("слишком ранняя сверка отказывает", False)
        except ReconcileTooEarly:
            check("слишком ранняя сверка отказывает", True)

    # 4. Сверка с правами, достаточными для нее (администратор стенда: только для проверки логики сверки)
    with adapter("admin_test", pw["admin_test"]) as a:
        rec = a.reconcile(art.key, art.slug, attempt_started_at=old)
        check("сверка находит пост по ключу", rec.outcome == FOUND and rec.post and rec.post.external_id == pub.external_id, repr(rec))
        rec = a.reconcile("echo-1-none%s" % run, "stand-none-%s" % run, attempt_started_at=old)
        check("сверка: нет поста = not_found", rec.outcome == NOT_FOUND, repr(rec))
        foreign = httpx.post(URL + "/wp-json/wp/v2/posts", auth=("admin_test", pw["admin_test"].replace(" ", "")), timeout=20,
                             json={"title": "чужая", "slug": "stand-foreign-%s" % run, "status": "publish", "content": "чужой пост"})
        rec = a.reconcile("echo-1-fr%s" % run, "stand-foreign-%s" % run, attempt_started_at=old)
        check("сверка: чужой пост с тем же slug = ambiguous", foreign.status_code == 201 and rec.outcome == AMBIGUOUS, repr(rec))
        # пост в корзине находится (status=trash запрашивается отдельно)
        httpx.delete(URL + "/wp-json/wp/v2/posts/%s" % pub.external_id, auth=("admin_test", pw["admin_test"].replace(" ", "")), timeout=20)
        rec = a.reconcile(art.key, art.slug, attempt_started_at=old)
        check("сверка видит пост в корзине", rec.outcome == FOUND and rec.post.remote_status == "trash", repr(rec))

    # 5. Повторная публикация того же slug не затирает чужое: WordPress выдает slug-2
    with adapter("author_test", pw["author_test"]) as a:
        again = a.publish(ArticlePayload("echo-1-b%s" % run, "stand-foreign-%s" % run, "Второй", "<p>текст</p>"))
        check("тот же slug дает slug-2", again.url.rstrip("/").endswith("-2"), again.url)
        # чужой пост (создан администратором выше) после повтора не изменен и не заменен
        fpost = httpx.get(URL + "/wp-json/wp/v2/posts", params={"slug": "stand-foreign-%s" % run, "context": "edit"},
                          auth=("admin_test", pw["admin_test"].replace(" ", "")), timeout=20).json()
        check("чужой пост цел: тот же текст и заголовок", len(fpost) == 1 and fpost[0]["content"]["raw"] == "чужой пост"
              and fpost[0]["title"]["raw"] == "чужая", repr([p.get("slug") for p in fpost]))

    # 6. Отзыв пароля приложения (отключение в кабинете): после отзыва вход не проходит
    with adapter("author_test", pw["author_test"]) as a:
        _, uuid = a.introspect()
        ok = a.revoke_app_password(uuid)
        r = a.check_access()
        check("пароль приложения отозван, вход закрыт", ok and (not r.ok) and r.problem in ("credentials", "not_logged_in"), repr((ok, r)))

    bad = RESULTS.count(False)
    print("ИТОГ: %d из %d прошли" % (len(RESULTS) - bad, len(RESULTS)))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
