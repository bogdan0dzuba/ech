"""Клиент переделывает текст статьи на сайте (publishing/rewrite_site.py): версии, проверка ответа, импорт. Без сети."""
import dataclasses
import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from test_article_announcements_api import URL, packet
from test_crosspost import World, approve, article
from test_draft_rewrite import BRIEF, HEADERS, PRICE, Chat, reviewed, sample  # noqa: F401
from test_publisher import T0

from echo_api import labels
from echo_api.models import Article, ArticleMedia, ArticleVariant, Brief, DraftVersion, Publication, now
from echo_api.notify import digest
from echo_api.publishing import content, crosspost, prices, publisher, rewrite, rewrite_site, service_publication
from echo_api.publishing.mdrender import render_markdown
from echo_api.publishing.repo_format import MAX_MD_QUOTES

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
    ({"2": P * 4 + "![x](01.media/a.png)"}, "", "article_link"),
    ({"2": P * 4 + " Скидка всем до конца месяца."}, "", "price"),
    ({"2": P * 4 + "\n\n- [q]: /zakaz\n\n[b][q]"}, "", "article_link"),
    ({"2": P * 4 + "\n\n> # Заголовок"}, "", "format"), ({}, "**Высота** шкафов", "format"),
    ({}, "Высота <шкафов>", "format"), ({"2": P * 100}, "", "length"), ({"2": "а" * 24_000}, "", "length"),
    ({"2": P * 4 + "\n\n" + ">" * (MAX_MD_QUOTES + 1) + " глубоко"}, "", "length")])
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


def posts(web, aid):
    return [(a["channel"], a["state"], a["body"], a["draft"]["edited"]) for a in card(web, aid)["announcements"]]


def test_posts_keep_their_text_when_the_article_changes(site, db):
    web, _, aid = site
    db.query(Publication).filter(Publication.channel != "site").delete()
    db.query(ArticleVariant).delete()
    db.commit()
    before = posts(web, aid)
    assert before and before[0][:2] == ("tg", "planned") and "Где мерить высоту" not in before[0][2]
    got = ask(web, aid, Chat(SHORT)).json()
    assert got["title"] == "Где мерить высоту шкафов" and posts(web, aid) == before
    first = got["site_draft"]["versions"][0]["id"]
    web.put(f"{URL}/{aid}/announcements/site/version", json={"id": first}, headers=HEADERS)
    assert posts(web, aid) == before
    db.expire_all()
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.channel == "tg"))
    assert (var.origin, var.approved_sha256, var.edited_at) == ("auto", None, None)


def test_kept_post_goes_by_itself_after_the_article(db):
    w = World(db)
    w.allow()
    aid = article(db, w.cid)
    art = db.get(Article, aid)
    text = crosspost.draft_body(db, art, "tg")
    crosspost.keep_texts(db, art, w.clock())
    crosspost.keep_texts(db, art, w.clock())
    art.title, art.body_md, art.content_sha256 = "Новый заголовок", "Новый текст. " * 40, "f" * 64
    art.status, art.approved_sha256 = "in_review", None
    db.commit()
    w.run(times=3)
    assert w.site.calls == 0 == w.tg_platform.calls
    approve(db, w.cid, aid)
    w.run(times=6)
    assert w.site.calls == 1 and w.tg_platform.calls == 1 and w.tg_row(aid).status == "published"
    assert w.tg.items[0].body.split("\n")[0] == text.split("\n")[0] and "Новый" not in w.tg.items[0].body
    assert db.scalar(select(func.count()).select_from(ArticleVariant)) == 1


def test_kept_post_leaves_with_the_channel_permission(db):
    w = World(db)
    user = w.allow()
    aid = article(db, w.cid)
    crosspost.keep_texts(db, db.get(Article, aid), w.clock())
    crosspost.revoke(db, w.cid, "tg", user_id=user, now=w.clock())
    db.commit()
    w.run(times=6)
    assert w.site.calls == 1 and w.tg_platform.calls == 0 and w.tg_row(aid) is None


PRICED = MD + "\n\nЗамер стоит 5 000 руб., доставка 2 000 руб. Гарантия 25 месяцев."


@pytest.mark.parametrize("text,code", [("Замер стоит 72 000 руб.", "price"), ("Замер стоит 25 000 руб.", "price"),
                                       ("Замер стоит 25 000 ₽.", "price"), ("Замер стоит 5.000 руб.", None),
                                       ("Замер стоит 5000 ₽, доставка 2 000 рублей.", None)])
def test_sums_are_compared_whole(site, db, text, code):
    web, client, aid = site
    content.import_article(db, client.id, file(PRICED), now=T0)
    db.commit()
    r = ask(web, aid, Chat(reply({"8": text})))
    assert r.json().get("error") == (code and "rewrite_" + code), r.text


@pytest.mark.parametrize("body", [PRICED.replace("5 000", "7 000"), PRICED])
def test_article_goes_out_after_the_price_changed(db, monkeypatch, body):
    monkeypatch.setattr(rewrite, "available", lambda *a: True)
    w = World(db)
    user = w.allow()
    brief = Brief(client_id=w.cid, data={"price_note": "Замер 5 000 руб."})
    db.add(brief)
    db.flush()
    aid = content.import_article(db, w.cid, file(PRICED), now=w.clock()).article_id
    db.commit()
    job = rewrite.start(db, art_of(db, aid), "site", "Короче", PRICE, user_id=user, now=w.clock())
    got = rewrite.Outcome(rewrite_site._check(SHORT, job)[0], "", None, 200)
    assert rewrite.finish(db, art_of(db, aid), job, got, user_id=user, now=w.clock()) is None
    db.get(Brief, w.cid).data = {"price_note": "Замер 7 000 руб."}
    db.commit()
    for _ in range(3):
        content.import_article(db, w.cid, file(body), now=w.clock())
        db.commit()
        assert body == PRICED or art_of(db, aid).body_md == body  # исправленный файл принят сразу
        assert db.scalar(select(Article.id).where(service_publication.acceptable())) is None  # решает клиент
        sha = art_of(db, aid).content_sha256
        content.approve_article(db, w.cid, aid, sha, user_id=user, role="client", now=w.clock())
        db.commit()
        w.run(times=2)
    assert w.site.calls == 1 and art_of(db, aid).body_md == body


def test_text_of_the_team_stays_among_the_versions(site, db):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    db.execute(update(Article).values(status="revision_requested"))
    db.commit()
    team = MD + "\n\nПоправили по вашей просьбе."
    content.import_article(db, client.id, file(team), now=T0)
    db.commit()
    versions = ask(web, aid, Chat(reply({"8": "Другое."}))).json()["site_draft"]["versions"]
    assert [v["ask"] for v in versions] == ["", "Сделайте начало короче", "", "Сделайте начало короче"]
    web.put(f"{URL}/{aid}/announcements/site/version", json={"id": versions[2]["id"]}, headers=HEADERS)
    assert art_of(db, aid).body_md == team


def test_same_file_returns_the_withdrawn_text_of_the_client(site, db):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    content.withdraw_article(db, client.id, art_of(db, aid).slug, now=T0)
    db.commit()
    assert content.import_article(db, client.id, file(), now=T0).status == "readmitted"
    db.commit()
    art = art_of(db, aid)
    assert art.title == "Где мерить высоту шкафов" and art.body_md != MD and art.withdrawn_at is None


def test_other_file_after_the_edited_article_is_published(site, db):
    web, client, aid = site
    ask(web, aid, Chat(SHORT))
    db.execute(update(Publication).where(Publication.channel == "site").values(status="published"))
    db.commit()
    got = content.import_article(db, client.id, file(MD + "\n\nЕще."), now=T0)
    assert (got.status, got.reason) == ("refused", "article_published") and "Еще." not in art_of(db, aid).body_md


def test_digest_does_not_call_the_edit_a_new_article(site, db):
    web, client, aid = site
    before = [r[:2] for r in digest.awaiting_articles(db, client.id, now())]
    ask(web, aid, Chat(SHORT))
    assert before and [r[:2] for r in digest.awaiting_articles(db, client.id, now())] == before


def test_money_is_reserved_for_the_long_answer(site, db):
    web, _, aid = site
    held = []
    chat = Chat(SHORT)
    ask(web, aid, lambda *a: held.append(db.scalar(select(DraftVersion.cost_kop).where(
        DraftVersion.status == "working"))) or chat(*a))
    assert held[0] >= 2 * PRICE.quote(len(MD), rewrite_site.MAX_TOKENS)


def test_repeated_link_is_not_lost(site, db):
    web, _, aid = site
    body = MD.replace("## Где ошибаются", P + "[Правила](https://example.org/rules)\n\n## Где ошибаются")
    content.import_article(db, db.get(Article, aid).client_id, file(body), now=T0)
    db.commit()
    assert ask(web, aid, Chat(reply({"5": P}))).json() == {"error": "rewrite_article_link"}


def test_article_history_names_the_change_of_the_article_only(site, db):
    web, _, aid = site
    from test_draft_rewrite import ask as post
    kinds = lambda: [h["kind"] for h in web.get(f"{URL}/{aid}/card").json()["history"]]  # noqa: E731
    post(web, aid, Chat())
    assert "draft_rewritten" not in kinds()
    ask(web, aid, Chat(SHORT))
    assert kinds().count("draft_rewritten") == 1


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
    old = "# Т\n\n1. пол\n\n   продолжение\n\n2. стена"
    text = rewrite_site._merge(old, "", {2: "другое\n\nи еще"})
    assert text == "# Т\n\n1. пол\n\n   другое\n\n   и еще\n\n2. стена"
    assert render_markdown(rewrite_site.split(text)[1]).count("<ol") == 1
    assert rewrite_site._merge(old, "", {2: ""}) == "# Т\n\n1. пол\n\n2. стена"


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


# ---------- личные данные за границу не уходят ----------

PERSON = ("Советует мастер Ильдар Хабибуллин, телефон +7 900 123-45-67, почта ildar@kuhni.ru. "
          "Марина поможет с замером. Салон на ул. Ленина, д. 5.")


@pytest.fixture
def private(site, db):
    web, client, aid = site
    item = dataclasses.replace(file(MD + "\n\n" + PERSON), title="Кухня с Гульнарой")
    content.import_article(db, client.id, item, now=T0)
    db.commit()
    return web, client, aid


def test_personal_data_of_the_article_goes_as_labels(private, db):
    web, _, aid = private
    chat = Chat(reply({"2": P * 5}))
    assert ask(web, aid, chat, "Короче, спросите Зульфию, +7 911 765-43-21").status_code == 200
    sent = json.dumps(chat.asked, ensure_ascii=False)
    assert [x for x in ("Ильдар", "Хабибуллин", "123-45", "ildar", "Марин", "Гульнар", "Ленина", "Зульфи", "765-43")
            if x in sent] == []
    assert "Заголовок: Кухня с ИМЯ" in chat.asked[0][1]["content"]
    art = art_of(db, aid)
    assert art.title == "Кухня с Гульнарой" and art.body_md.endswith(PERSON)  # чего не просили, осталось слово в слово


def labels_of(chat, number):
    """Абзац статьи таким, каким его увидела нейросеть."""
    return chat.asked[0][1]["content"].split("[%d]\n" % number)[1].split("\n\n")[0]


def test_labels_come_back_in_the_changed_paragraph(private, db):
    web, _, aid = private
    chat = Chat("нет")
    ask(web, aid, chat)
    seen = labels_of(chat, 8)
    assert ask(web, aid, Chat(reply({"8": "Коротко. " + seen}))).status_code == 200
    assert art_of(db, aid).body_md.endswith("Коротко. " + PERSON)


@pytest.mark.parametrize("extra,code", [("Звоните ЛИЧНОЕ9.", "personal"), ("Ждет ИМЯ9.", "labels"),
                                        ("Ждет Имя1.", "labels"),
                                        ("Ждет Сергей Сидоров.", "personal"), ("Телефон +7 922 111-22-33.", "personal"),
                                        ("Салон на ул. Мира, д. 7.", "personal")])
def test_new_personal_data_in_the_article_is_refused(private, db, extra, code):
    web, _, aid = private
    chat = Chat(reply({"2": P * 4 + extra}))
    assert ask(web, aid, chat).json() == {"error": "rewrite_" + code} and len(chat.asked) == 2
    chat = Chat(reply({"2": P * 4}, "Кухня. " + extra))  # в заголовке то же
    assert ask(web, aid, chat).json() == {"error": "rewrite_" + code}
    assert art_of(db, aid).source_sha256 is None


def test_contact_of_the_ask_does_not_get_into_the_article(site, db):
    web, _, aid = site
    chat = Chat(reply({"2": P * 4 + "Звоните ЛИЧНОЕ1."}))
    assert ask(web, aid, chat, "Добавьте телефон +7 900 123-45-67").json() == {"error": "rewrite_personal"}


def test_surname_known_later_is_hidden_from_the_start(site, db):
    web, client, aid = site
    body = MD.replace("## Как мерить", "Мельник советует мерить дважды.\n\n## Как мерить")
    body += "\n\nСоветы дал мастер Мельник."
    content.import_article(db, client.id, file(body), now=T0)
    db.commit()
    chat = Chat(SHORT)
    ask(web, aid, chat)
    assert "Мельник" not in json.dumps(chat.asked, ensure_ascii=False)


def test_article_that_cannot_be_hidden_does_not_leave(site, db, monkeypatch):
    web, _, aid = site

    def leak(self, text, **kw):
        if kw.get("ask"):
            return text
        raise labels.Leak
    monkeypatch.setattr(labels.Labels, "hide", leak)
    chat = Chat(SHORT)
    assert ask(web, aid, chat).json() == {"error": "rewrite_private"} and not chat.asked
    assert db.scalar(select(func.count()).select_from(DraftVersion)) == 0


def test_looped_answer_is_refused_before_the_slow_rules(site, db, monkeypatch):
    web, _, aid = site
    monkeypatch.setattr(rewrite_site, "problems", None)
    assert ask(web, aid, Chat(reply({"2": "а" * 24_000}))).json() == {"error": "rewrite_length"}
