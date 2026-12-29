"""Клиент переделывает текст статьи на сайте (publishing/rewrite_site.py): версии, проверка ответа, импорт. Без сети."""
import dataclasses
import json
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from test_article_announcements_api import URL, packet
from test_crosspost import World, article
from test_draft_rewrite import BRIEF, HEADERS, PRICE, Chat, reviewed, sample  # noqa: F401
from test_publisher import T0

from echo_api import labels
from echo_api.models import Article, ArticleMedia, Brief, DraftVersion, Publication, now
from echo_api.publishing import content, prices, publisher, rewrite, rewrite_site, service_publication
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
    assert back.status_code == 200 and back.json()["site_draft"]["edited"] is True
    art = art_of(db, aid)
    assert (art.source_sha256, art.html) == (source, render_markdown(MD)) and art.content_sha256 != source
    assert db.scalar(ok) is None


@pytest.mark.parametrize("withdrawn", [True, False])
def test_first_version_does_not_pass_for_the_new_file(site, db, withdrawn):
    """Файл сменился после переделки: возврат первой версии это старый текст, система его не выпустит."""
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    db.execute(update(Article).values(withdrawn_at=T0 if withdrawn else None))
    db.commit()
    new = file(MD + "\n\nНовый абзац.")
    content.import_article(db, client.id, new, now=T0)
    db.commit()
    first = card(web, aid)["site_draft"]["versions"][0]["id"]
    assert web.put(f"{URL}/{aid}/announcements/site/version", json={"id": first}, headers=HEADERS).status_code == 200
    content.import_article(db, client.id, new, now=T0)
    db.commit()
    art = art_of(db, aid)
    assert art.source_sha256 == new.content_sha256 != art.content_sha256 and art.html == render_markdown(MD)
    assert db.scalar(select(Article.id).where(service_publication.acceptable())) is None


def test_renamed_file_does_not_bring_the_declined_text_back(site, db):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    db.execute(update(Article).values(status="rejected"))
    db.commit()
    got = content.import_article(db, client.id, dataclasses.replace(file(), slug="drugoe-imya"), now=T0)
    db.commit()
    assert got.status == "created"
    assert db.scalar(select(Article.id).where(service_publication.acceptable())) is None


def test_renamed_file_of_a_published_article_is_refused(site, db):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    db.execute(update(Publication).where(Publication.channel == "site").values(status="published"))
    db.commit()
    got = content.import_article(db, client.id, dataclasses.replace(file(), slug="drugoe-imya"), now=T0)
    assert (got.status, got.reason) == ("refused", "same_text_started")


def test_new_date_of_the_file_reaches_the_edited_article(site, db):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    later = T0 + timedelta(days=9)
    content.import_article(db, client.id, dataclasses.replace(file(MD + "\n\nЕще."), publish_after=later), now=T0)
    db.commit()
    assert art_of(db, aid).publish_after == later


@pytest.mark.parametrize("change", [{"status": "revision_requested"}, {"status": "rejected"}, {"withdrawn_at": T0},
                                    {"source": "api"}])
def test_only_a_waiting_article_can_be_changed(site, db, change):
    web, _, aid = site
    db.execute(update(Article).values(**change))
    db.commit()
    assert card(web, aid)["site_draft"] is None
    chat = Chat(SHORT)
    assert ask(web, aid, chat).json() == {"error": "not_decidable"} and not chat.asked


def test_text_given_to_a_person_is_not_changed(site, db):
    """Текст уже скопировали для ручной публикации: на сайте окажется он."""
    web, client, aid = site
    pub = db.scalar(select(Publication.id).where(Publication.channel == "site"))
    content.audit(db, client.id, "manual_text_shown", role="client", object_id=pub, now=T0)
    db.commit()
    assert ask(web, aid, Chat(SHORT)).json() == {"error": "not_decidable"}


def test_approval_ends_with_the_change(site, db):
    web, _, aid = site
    db.execute(update(Article).values(status="approved", approved_sha256=Article.content_sha256, approved_at=T0))
    db.commit()
    ask(web, aid, Chat(SHORT))
    art = art_of(db, aid)
    assert (art.approved_sha256, art.approved_at, art.approved_by) == (None, None, None)


def test_changed_price_is_still_old_after_a_rewrite(site, db):
    """Цену в анкете сменили, а в статье прежняя: просьба о другом абзаце старую цену не подтверждает."""
    web, client, aid = site
    brief = Brief(client_id=client.id, data={"price_note": "Замер 5 000 руб."})
    db.add(brief)
    db.flush()
    content.import_article(db, client.id, file(MD + "\n\nЗамер стоит 5 000 руб."), now=T0)
    brief.data = {"price_note": "Замер 7 000 руб."}
    db.commit()
    assert prices.changed(db, art_of(db, aid))
    assert ask(web, aid, Chat(SHORT)).status_code == 200
    assert prices.changed(db, art_of(db, aid))


def test_too_long_article_is_refused_before_paying(site, db):
    web, _, aid = site
    db.execute(update(Article).values(body_md=(P * 5 + "\n\n") * 100))
    db.commit()
    chat = Chat(SHORT)
    assert ask(web, aid, chat).json() == {"error": "rewrite_long"} and not chat.asked


def test_old_article_does_not_leave_while_the_new_one_is_written(db):
    w = World(db)
    aid = article(db, w.cid)
    row = DraftVersion(client_id=w.cid, article_id=aid, channel="site", status="working", cost_kop=1, day=T0.date(),
                       created_at=w.clock() + timedelta(minutes=20))
    db.add(row)
    db.commit()
    w.run(times=4)
    assert w.site.calls == 0
    row.status = "failed"
    db.commit()
    w.run(times=3)
    assert w.site.calls == 1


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
    ({"2": P * 4 + " Бот @kuhni"}, "", "personal"), ({"2": P * 4 + " Подробнее на evil.ru"}, "", "article_link"),
    ({"2": P * 4 + " tg://resolve"}, "", "article_link"), ({}, "Высота на evil.ru", "article_link"),
    ({"2": P * 4 + " <script>x</script>"}, "", "format"), ({"2": "# Заголовок\n\n" + P * 4}, "", "format"),
    ({"99": "нет такого"}, "", "format"), ({"2": P * 4 + " Всего 5 000 руб."}, "", "price"),
    ({"2": P * 4 + " Гарантируем результат."}, "", "promise"), ({"2": P * 4 + " Высота 91 см."}, "", "number"),
    ({"2": "", "3": "", "4": "", "7": ""}, "", "length"), ({}, "", "same"), ({}, "ш" * 200, "length"),
    ({"2": P * 4 + " Спросите мастера Ивана Петрова."}, "", "personal"),
    ({"2": P * 4 + " Пишите КОНТАКТ1"}, "", "article_link"),
    ({"6": P * 5}, "", "article_link"), ({"6": P * 5 + "[b][q]\n\n[q]: /zakaz"}, "", "article_link"),
    ({"2": P * 4 + "[b][q]\n\n[q]: /zakaz"}, "", "article_link"), ({"2": P * 4 + "нев\u200bидимка"}, "", "format"),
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


def test_odd_symbols_that_were_in_the_article_do_not_block_it(site, db):
    """Импорт такие знаки принимает: просьба о другом абзаце из-за них не проваливается."""
    web, client, aid = site
    content.import_article(db, client.id, file(MD + "\n\nСлово\u00adперенос,\tтабуляция и КОНТАКТ1."), now=T0)
    db.commit()
    assert ask(web, aid, Chat(SHORT)).status_code == 200


def test_paragraph_inside_a_list_item_keeps_its_place():
    job = rewrite.Job(None, "site", None, [], 1, "# Т\n\n1. пол\n\n   продолжение\n\n2. стена", "", (), None, 0)
    text, _ = rewrite_site._merge(reply({"2": "другое\n\nи еще"}), job)
    assert text == "# Т\n\n1. пол\n\n   другое\n\n   и еще\n\n2. стена"
    assert render_markdown(rewrite_site.split(text)[1]).count("<ol") == 1
    assert rewrite_site._merge(reply({"2": ""}), job)[0] == "# Т\n\n1. пол\n\n2. стена"


# ---------- личные данные за границу не уходят ----------


def private(db, aid, body=MD + "\n\nСоветует мастер Ильдар Хабибуллин, +7 900 123-45-67."):
    db.execute(update(Article).values(title="Кухня с Мариной", body_md=body, html=render_markdown(body)))
    db.commit()


def test_personal_data_of_the_article_goes_as_labels_and_comes_back(site, db):
    web, client, aid = site
    reviewed(db, client.id, {**BRIEF, "facts": "Замеры ведет Зульфия"})
    private(db, aid)
    chat = Chat(reply({"2": P * 4 + " Замеры ведет ИМЯ1.", "8": "Коротко: советует ЛИЧНОЕ1, ЛИЧНОЕ2."}))
    assert ask(web, aid, chat, "Добавьте, что замеры ведет Гульнара").status_code == 200
    sent = json.dumps(chat.asked, ensure_ascii=False)
    assert "[8]\\nСоветует мастер ЛИЧНОЕ1, ЛИЧНОЕ2." in sent and "Замеры ведет ИМЯ" in sent
    assert not any(x in sent for x in ("Зульфи", "Марин", "Ильдар", "Хабибуллин", "Гульнар", "123-45"))
    art = art_of(db, aid)
    assert art.title == "Кухня с Мариной"
    assert art.body_md.endswith("Коротко: советует Ильдар Хабибуллин, +7 900 123-45-67.")
    assert "Замеры ведет Гульнара." in art.body_md


@pytest.mark.parametrize("blocks,title,code", [
    ({"2": P * 4 + " Звоните: ЛИЧНОЕ1"}, "", "personal"), ({"2": P * 4 + " Ждет ИМЯ7."}, "", "labels"),
    ({}, "Кухня с ИМЯ9", "labels"), ({"2": P * 4 + " Ждет Сергей Сидоров."}, "", "personal"),
    ({"2": P * 4 + " Ждет ИМЯ1 ИМЯ2."}, "", "personal")])
def test_labels_in_the_answer_are_checked(site, db, blocks, title, code):
    web, _, aid = site
    private(db, aid)
    before = rewrite_site.text_of(art_of(db, aid))
    chat = Chat(reply(blocks, title))
    said = "Подпишите: Гульнара. Фамилия Петрова, +7 900 765-43-21"
    assert ask(web, aid, chat, said).json() == {"error": "rewrite_" + code}
    assert len(chat.asked) == 2 and "Гульнара" not in json.dumps(chat.asked, ensure_ascii=False)
    assert rewrite_site.text_of(art_of(db, aid)) == before


def test_article_that_cannot_be_hidden_is_not_sent(site, db, monkeypatch):
    web, _, aid = site
    private(db, aid, MD + "\n\nMаpина ждет")  # буквы двух алфавитов
    chat = Chat(SHORT)
    assert ask(web, aid, chat).json() == {"error": "rewrite_private"} and chat.asked == []
    private(db, aid)
    # метка накрыла границу абзацев: номера съехали бы, и правка легла бы не туда
    monkeypatch.setattr(labels.Labels, "hide", lambda self, text, **kw: text.replace("\n\n", " ", 3))
    assert ask(web, aid, chat).json() == {"error": "rewrite_private"} and chat.asked == []


def test_name_with_the_letter_yo_stays_known(site, db):
    web, _, aid = site
    private(db, aid, MD + "\n\nСоветует Артём Петров.")
    assert ask(web, aid, Chat(reply({"8": "Коротко: советует ЛИЧНОЕ1."}))).status_code == 200
    assert art_of(db, aid).body_md.endswith("Коротко: советует Артем Петров.")


def test_article_with_a_picture_keeps_it(site, db):
    web, client, aid = site
    db.add(ArticleMedia(article_id=aid, client_id=client.id, name="a.webp", role="inline", mime="image/webp", width=800,
                        height=600, size=1, sha256="0" * 64, alt="Схема кухни", data=b"x"))
    shot = "![Схема кухни](01.media/a.webp)"
    body = MD + "\n\n" + shot
    html = render_markdown(body, stem="01", media={"a.webp": (800, 600)})
    db.execute(update(Article).values(body_md=body, html=html))
    db.commit()
    assert "echo-media:a.webp" in html
    assert ask(web, aid, Chat(reply({"8": ""}))).json() == {"error": "rewrite_article_link"}
    assert ask(web, aid, Chat(SHORT)).status_code == 200
    art = art_of(db, aid)
    assert "echo-media:a.webp" in art.html and shot in art.body_md
    assert rewrite_site._render(db, art, MD) is None  # второй заслон: разбор дал другие картинки


def test_code_block_is_one_paragraph():
    assert rewrite_site.blocks("а\n\n```\nб\n\nв\n```\n\nг") == ["а", "```\nб\n\nв\n```", "г"]


@pytest.mark.parametrize("spent,left", [(28_600, 30), (28_700, 0)])
def test_counter_promises_only_what_the_server_allows(site, db, spent, left):
    web, client, aid = site
    db.add(DraftVersion(client_id=client.id, article_id=aid, channel="site", status="failed", cost_kop=spent,
                        day=now().date()))
    db.commit()
    assert card(web, aid)["site_draft"]["left"] == left
