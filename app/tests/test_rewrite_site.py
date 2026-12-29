"""Клиент переделывает текст статьи на сайте (publishing/rewrite_site.py): версии, проверка ответа, импорт. Без сети."""
import dataclasses
import json

import pytest
from sqlalchemy import select, update
from test_article_announcements_api import URL, packet
from test_draft_rewrite import HEADERS, PRICE, Chat, sample  # noqa: F401
from test_publisher import T0

from echo_api.models import Article, DraftVersion, Publication
from echo_api.publishing import content, publisher, rewrite, rewrite_site, service_publication
from echo_api.publishing.mdrender import render_markdown

P = "Высоту верхних шкафов считают от столешницы, а не от пола. Проверьте это до заказа техники. "
MD = "\n\n".join(["## Как мерить", P * 4, "- пол\n- стена", "| Шкаф | Высота |\n|---|---|\n| верхний | 72 см |",
                  "## Где ошибаются", P * 5 + "[Правила](https://example.org/rules)", P * 5])


def file(body=MD):
    return dataclasses.replace(packet(html=render_markdown(body), body=body), ymyl="нет")


def reply(blocks=None, title=""):
    return json.dumps({"title": title, "blocks": blocks or {}}, ensure_ascii=False)


SHORT = reply({"2": "Меряйте от столешницы. " + P * 3}, "Где мерить высоту шкафов")


@pytest.fixture
def site(sample, db):  # noqa: F811
    web, client, aid = sample
    content.import_article(db, client.id, file(), now=T0)
    db.commit()
    return web, client, aid


def ask(web, aid, chat, text="Сделайте начало короче"):
    from test_draft_rewrite import ask as post
    return post(web, aid, chat, text, "site")


def card(web, aid):
    return web.get(f"{URL}/{aid}").json()


def art_of(db, aid) -> Article:
    db.expire_all()
    return db.get(Article, aid)


def test_only_named_blocks_change_and_the_version_waits_for_the_client(site, db):
    web, client, aid = site
    before = card(web, aid)
    assert before["site_draft"]["edited"] is False and before["site_draft"]["can_rewrite"] is True
    db.execute(update(Article).values(status="approved", approved_sha256=Article.content_sha256))
    db.commit()
    chat = Chat(SHORT)
    got = ask(web, aid, chat)
    assert got.status_code == 200, got.text
    after = got.json()
    assert "[2]\n" + P.strip()[:20] in chat.asked[0][1]["content"]
    assert (after["title"], after["status"]) == ("Где мерить высоту шкафов", "in_review")
    d = after["site_draft"]
    assert d["edited"] and not d["approved"] and d["left"] == 29
    assert [(v["ask"], v["current"]) for v in d["versions"]] == [("", False), ("Сделайте начало короче", True)]
    art = art_of(db, aid)
    old, new = rewrite_site.blocks(MD), rewrite_site.blocks(art.body_md)
    assert [n for n, (a, b) in enumerate(zip(old, new, strict=True), 1) if a.strip() != b] == [2]
    assert publisher.Publisher._markdown(art, ()) == (art.body_md, False)  # публикатор примет: html из того же текста
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": after["content_sha256"]},
                 headers=HEADERS)
    assert r.status_code == 200 and r.json()["site_draft"]["approved"] is True


def test_system_never_accepts_the_text_of_the_client(site, db):
    web, client, aid = site
    source = art_of(db, aid).content_sha256
    ok = select(Article.id).where(service_publication.acceptable())
    assert db.scalar(ok) == aid
    ask(web, aid, Chat(SHORT))
    assert db.scalar(ok) is None
    content.import_article(db, client.id, file(), now=T0)  # тот же файл еще раз
    db.commit()
    art = art_of(db, aid)
    assert db.scalar(ok) is None and art.title == "Где мерить высоту шкафов" and art.source_sha256 == source
    first = card(web, aid)["site_draft"]["versions"][0]["id"]
    back = web.put(f"{URL}/{aid}/announcements/site/version", json={"id": first}, headers=HEADERS)
    assert back.status_code == 200 and back.json()["site_draft"]["edited"] is False
    art = art_of(db, aid)
    assert (art.content_sha256, art.source_sha256, art.html) == (source, None, render_markdown(MD))
    assert db.scalar(ok) == aid  # вернули наш текст: выходит как раньше


@pytest.mark.parametrize("status,withdrawn,kept", [("in_review", False, True), ("revision_requested", False, False),
                                                  ("in_review", True, False)])
def test_new_file_from_the_repository(site, db, status, withdrawn, kept):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    db.execute(update(Article).values(status=status, withdrawn_at=T0 if withdrawn else None))
    db.commit()
    new = MD + "\n\nНовый абзац."
    got = content.import_article(db, client.id, file(new), now=T0)
    db.commit()
    art = art_of(db, aid)
    assert got.status == ("unchanged" if kept else "updated")
    assert (art.title == "Где мерить высоту шкафов") is kept and ("Новый абзац" in art.body_md) is not kept
    assert (art.source_sha256 is not None) is kept and art.withdrawn_at is None


@pytest.mark.parametrize("blocks,title,code", [
    ({"2": P * 4 + " Подробнее: https://evil.example/x"}, "", "article_link"),
    ({"2": P * 4 + " Бот @kuhni"}, "", "article_link"), ({"2": P * 4 + " Подробнее на evil.ru"}, "", "article_link"),
    ({"2": P * 4 + " tg://resolve"}, "", "article_link"), ({}, "Высота на evil.ru", "article_link"),
    ({"2": P * 4 + " <script>x</script>"}, "", "format"), ({"2": "# Заголовок\n\n" + P * 4}, "", "format"),
    ({"99": "нет такого"}, "", "format"), ({"2": P * 4 + " Всего 5 000 руб."}, "", "price"),
    ({"2": P * 4 + " Гарантируем результат."}, "", "promise"), ({"2": P * 4 + " Высота 91 см."}, "", "number"),
    ({"2": "", "3": "", "4": "", "6": "", "7": ""}, "", "length"), ({}, "", "same"), ({}, "ш" * 200, "length"),
    ({"2": P * 4 + " Спросите мастера Ивана Петрова."}, "", "personal"),
    ({"2": P * 4 + " Пишите КОНТАКТ1"}, "", "article_link"),
    ({"2": P * 4 + "![x](01.media/a.png)"}, "", "article_link")])
def test_answer_is_checked(site, db, blocks, title, code):
    web, _, aid = site
    chat = Chat(reply(blocks, title))
    assert ask(web, aid, chat).json() == {"error": "rewrite_" + code} and len(chat.asked) == 2
    art = art_of(db, aid)
    assert art.body_md == MD and art.source_sha256 is None


def test_letter_yo_is_replaced_only_in_new_text(site, db):
    web, _, aid = site
    ask(web, aid, Chat(reply({"2": "Её меряют от столешницы. " + P * 3}, "Счёт высоты")))
    art = art_of(db, aid)
    assert art.title == "Счет высоты" and "Ее меряют" in art.body_md


def test_published_article_is_not_touched(site, db):
    web, _, aid = site
    db.execute(update(Publication).where(Publication.channel == "site").values(maybe_posted=True))
    db.commit()
    assert card(web, aid)["site_draft"] is None
    assert ask(web, aid, Chat(SHORT)).json() == {"error": "not_decidable"}


def test_article_and_posts_share_the_limit_and_do_not_mix(site, db):
    web, _, aid = site
    from test_draft_rewrite import ask as post
    from test_draft_rewrite import shown
    assert post(web, aid, Chat()).status_code == 200
    ask(web, aid, Chat(SHORT))
    c = card(web, aid)
    assert c["site_draft"]["left"] == 28 == shown(web, aid)[0]["draft"]["left"]
    assert len(c["site_draft"]["versions"]) == 2 == len(shown(web, aid)[0]["draft"]["versions"])
    tg = db.scalar(select(DraftVersion.id).where(DraftVersion.channel == "tg", DraftVersion.status == "done"))
    r = web.put(f"{URL}/{aid}/announcements/site/version", json={"id": str(tg)}, headers=HEADERS)
    assert r.status_code == 404
    r = web.put(f"{URL}/{aid}/announcements/site/approve", json={"sha": "0" * 64}, headers=HEADERS)
    assert r.status_code == 404


def test_full_answer_fits_the_limit():
    """Самая длинная обычная статья: две попытки дешевле 30 рублей, в 300 рублей входит от 10 просьб."""
    chars = 20_000 + len(rewrite_site.SYSTEM) + 2 * rewrite_site.MAX_TOKENS + 2000
    assert PRICE.quote(chars, rewrite_site.MAX_TOKENS) * rewrite.TRIES < 3000
