"""Статья с прежней ценой сама не выходит (Issue #388, prices.py). Настоящий PostgreSQL, площадка поддельная."""
import threading
from datetime import timedelta

import pytest
from sqlalchemy import event, select, text, update
from test_manual_publication import take
from test_publisher import (
    T0,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    consent,
    make_client,
    pub,
    publisher,
    sha,
    variant,
)
from test_publishing_import import NOW, art, export_brief, run_import, write
from test_repo_auto_merge import opened
from test_site_repo_publisher import row

from echo_api import articles_routes, brief
from echo_api.database import session_factory
from echo_api.models import Article, ArticleVariant, AuditLog, Brief, Client, Publication
from echo_api.publishing import __main__ as cli
from echo_api.publishing import attention, old_prices, prices
from echo_api.publishing import content as c
from echo_api.publishing import publisher as P

OLD, NEW = "Кухня от 150 000 руб.", "Кухня от 170 000 руб."
TEXT = "Кухня под ключ стоит от 150 000 рублей."


def save(db, cid, price_note, **more):
    """Клиент сохранил бриф, владелец одобрил и выгрузил его: возвращает brief_sha для карточки."""
    data = {"company": "Кухни", "price_note": price_note, **more}
    full = brief.public_full_sha(brief.public_text(data, brief.site_domain(db, cid)))
    db.merge(Brief(client_id=cid, data=data, approved_sha=full, exported_sha=full))
    export_brief(db, cid, sha=full)
    return full


def imp(db, cid, body=TEXT, slug="kak-vybrat", variants=(), now=T0):
    r = c.import_article(db, cid, c.ImportedArticle(
        slug=slug, title="Как выбрать кухню", html="<p>%s</p>" % body, body_md=body, content_sha256=sha(slug + body),
        merge_sha="a" * 40, variants=tuple(variants), ymyl="нет"), now=now)
    db.commit()
    return r


def ready(db, cid, **kw):
    aid = imp(db, cid, **kw).article_id
    approve(db, cid, aid)
    return aid


def go(clock=None, alerts=None, plat=None, **channels):
    plat = plat or Platform()
    channels = channels or {"site": FakeChannel(plat)}
    report = publisher(Source(**channels), clock or FakeClock(), alerts, page_ok=lambda u: True).run_once()
    return plat, report


def state(db, aid):
    a = db.get(Article, aid, populate_existing=True)
    return a.status, a.approved_sha256 is not None, a.withdrawn_at is not None


STOPPED, WAITING = ("in_review", False, True), ("approved", True, False)


# ---------- что считается ценой ----------

def test_price_sha_ignores_layout_and_sees_price():
    base = {"price_note": "- Кухня от 150 000 руб.\n- Замер бесплатно"}
    same = {"price_note": "\u2022 замер  бесплатно;\n\nКУХНЯ от 150\u00a0000 руб", "company": "Другой текст, 20 лет",
            "tone": "Просто"}
    assert prices.price_sha(base) == prices.price_sha(same)
    for other in ({"price_note": "Кухня от 150 001 руб.\nЗамер бесплатно"}, {"price_note": "Кухня от 150 000 руб."},
                  {**base, "services": "Шкаф 30 000 \u20bd"}, {}):
        assert prices.price_sha(other) != prices.price_sha(base), other
    assert prices.price_sha({"company": "Работаем 20 лет, 5 тыс. клиентов", "price_note": "  \n"}) is None
    assert prices.price_sha(None) is None


@pytest.mark.parametrize("words,found", [
    ("Стоит 150 000 рублей", True), ("от 5000 \u20bd", True), ("за 90 $ в месяц", True), ("обойдется в 200 тыс.", True),
    ("Цена зависит от размера.\nНапример, 3 метра", True), ("Скидка 10%", True), ("Кухня обойдется в 150000", True),
    ("Замер бесплатный", True), ("Стоимость зависит от размера", False), ("Высота 90 см, 3 ряда", False),
    ("Работаем с 2015 года", False), ("О цене скажет мастер.\n\nВысота 90 см", False), ("", False), (None, False),
    ("Замерить 10 раз", False),
    ("Кухня обойдется в 90 тысяч", True), ("Нужно 1,5 миллиона", True), ("это 90к", True), ("за 90 т.р.", True),
    ("Обойдется в полтора миллиона", True), ("Платить в 2 этапа", True), ("Соотношение 2 к 1", False),
    ("Платформа на 2 этажа", False), ("Тысячи клиентов", False),
    ("Кухня за 150000 с монтажом", True), ("Кухня за 150 000 с монтажом", True), ("Кухня за 160000 с монтажом", False),
    ("Кухня за 150.000 с монтажом", True), ("Кухня за 150&nbsp;000 с монтажом", True), ("за 5000 тенге", True),
    ("за \u00a3500", True), ("это 1500 AED", True), ("Высота 2,5 м", False),
])
def test_mentions(words, found):
    assert prices.mentions(words, prices.price_lines({"price_note": OLD + "\nс 2015 года\nзамер бесплатно"})) is found


def test_free_is_a_price_only_when_brief_says_so():
    assert prices.mentions("Доставка бесплатно", ["кухня 5 руб"]) is False


# ---------- публикатор ----------

def test_changed_price_drops_approval_and_article_does_not_go(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    alerts = Alerts()
    later = ready(db, cid, slug="pozzhe")
    db.get(Article, later).publish_after = T0 + timedelta(days=9)
    db.commit()
    save(db, cid, NEW)
    plat, report = go(alerts=alerts)
    assert pub(db, later).last_reason == "" and not pub(db, later).alert_pending and state(db, later) == WAITING
    assert plat.calls == 0 and report.counts["price_changed"] == 1
    assert state(db, aid) == STOPPED
    assert (pub(db, aid).status, pub(db, aid).last_reason) == ("pending", "price_changed")
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_withdrawn"))
    assert log.detail["reason"] == "price_changed" and log.detail["was_approved"]
    assert len(alerts) == 1 and "\nkuhni.ru\n- Статья: kak-vybrat.\n" in alerts[0] and "сменились цены" in alerts[0]
    assert "/admin/clients/%s" % cid in alerts[0]
    go(alerts=alerts)
    assert len(alerts) == 1  # об одной остановке сказано один раз
    # согласовать прежний текст нельзя, новый по новым ценам выходит
    assert not c.approve_article(db, cid, aid, art(db).content_sha256, user_id=None, role="client", now=T0)
    db.rollback()
    assert imp(db, cid, body="Кухня от 170 000 рублей.").status == "updated"
    approve(db, cid, aid)
    assert go()[0].calls == 1 and pub(db, aid).status == "published"


def test_price_check_leaves_others_alone(db):
    """Прежние цены, текст без цен, бриф без цен, другая правка брифа и сосед: статьи выходят."""
    cid, other = make_client(db), make_client(db, slug="sosed", site="https://sosed.ru")
    imp(db, cid, slug="do-brifa")  # брифа еще нет: сверять не с чем
    save(db, cid, OLD)
    save(db, other, OLD)
    for slug, body in (("bez-ceny", "Как выбрать фасады кухни."), ("sosed", TEXT)):
        ready(db, other if slug == "sosed" else cid, slug=slug, body=body)
    assert {a.slug: a.price_sha is not None for a in db.scalars(select(Article))} == {
        "do-brifa": False, "bez-ceny": False, "sosed": True}
    save(db, cid, NEW)
    save(db, other, OLD, tone="Просто", services="Кухни на заказ")
    plat, _ = go()
    assert plat.calls == 2


def test_price_is_checked_even_if_brief_is_not_approved_yet(db):
    """Правка цены действует сразу после сохранения, до просмотра и выгрузки брифа."""
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    db.get(Brief, cid).data = {"company": "Кухни", "price_note": NEW}
    db.commit()
    assert go()[0].calls == 0 and state(db, aid) == STOPPED


def test_auto_accepted_article_is_stopped_before_acceptance(db, monkeypatch):
    """Статью примет система: с прежней ценой она ее не принимает и не отправляет."""
    from echo_api.publishing import service_publication

    cid = make_client(db)
    save(db, cid, OLD)
    aid = imp(db, cid).article_id
    monkeypatch.setattr(service_publication, "candidate", lambda now: Article.id == aid)
    save(db, cid, NEW)
    assert go()[0].calls == 0
    assert state(db, aid) == STOPPED


def test_not_due_article_waits_untouched(db):
    """Клиент мог поправить цену и вернуть ее: статью с датой позже снимаем не раньше срока."""
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    db.get(Article, aid).publish_after = T0 + timedelta(days=2)
    db.commit()
    save(db, cid, NEW)
    go()
    assert state(db, aid) == WAITING
    save(db, cid, OLD)
    assert go(FakeClock(T0 + timedelta(days=3)))[0].calls == 1


@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize("marks", [True, False])
def test_possible_post_is_reconciled_first(db, found, marks):
    """Прошлая отправка могла дойти: сначала сверка. Пост нашелся: статья вышла; нет: остановка следом.
    marks=False: после восстановления базы человек ответил «не вышла», осталось только начало окна (решение 1894)."""
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    plat, clock = Platform(), FakeClock()
    p = pub(db, aid)
    if found:
        plat.add(p.idempotency_key)
    p.maybe_posted, p.reconcile_first, p.attempt_started_at = marks, marks, T0 - timedelta(days=2)
    db.commit()
    save(db, cid, NEW)
    go(clock, plat=plat)
    clock.advance(minutes=10)
    go(clock, plat=plat)
    assert plat.calls == 0
    assert pub(db, aid).status == ("published" if found else "pending")
    assert state(db, aid) == (WAITING if found else STOPPED)


def test_possible_post_without_reconcile_goes_to_human(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    p = pub(db, aid)
    p.maybe_posted, p.reconcile_first = True, True
    db.commit()
    save(db, cid, NEW)
    plat = Platform()
    alerts = Alerts()
    go(plat=plat, alerts=alerts, site=FakeChannel(plat, auto=False))
    p = pub(db, aid)
    assert (plat.calls, p.status, p.needs_human, p.last_reason) == (0, "failed", True, "price_changed")
    assert len(alerts) == 1
    # человек проверил площадку и цены: статья идет, тупика нет
    c.retry_failed(db, cid, p.id, user_id=None, role="admin", now=T0)
    db.commit()
    go(plat=plat, site=FakeChannel(plat, auto=False))
    assert plat.calls == 1 and pub(db, aid).status == "published"


def test_price_changed_between_claim_and_send(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)

    class Late(FakeChannel):
        def reconcile(self, item, **kw):
            save(db, cid, NEW)
            return super().reconcile(item, **kw)

    p = pub(db, aid)
    p.maybe_posted, p.reconcile_first, p.attempt_started_at = True, True, T0 - timedelta(days=2)
    db.commit()
    plat = Platform()
    go(plat=plat, site=Late(plat))
    assert plat.calls == 0 and pub(db, aid).status == "pending"


# ---------- посты каналов ----------

@pytest.mark.parametrize("post,status", [("От 150 000 рублей {{article_url}}", "failed"),
                                         ("Как выбрать {{article_url}}", "published")])
def test_post_with_old_price_is_not_sent(db, post, status):
    cid = make_client(db)
    save(db, cid, OLD)
    user = consent(db, cid)
    aid = ready(db, cid, variants=[variant("tg", post)])
    v = db.scalar(select(ArticleVariant))
    assert c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=user, role="client", now=T0)
    db.commit()
    assert go()[0].calls == 1
    save(db, cid, NEW)
    plat = Platform()
    go(tg=FakeChannel(plat, channel="tg", auto=False))
    p = pub(db, aid, "tg")
    assert p.status == status and plat.calls == (status == "published")
    assert pub(db, aid).status == "published" and state(db, aid) == WAITING  # вышедшую статью не трогаем


def test_post_waits_together_with_its_stopped_article(db):
    """Статья еще не вышла: останавливается она, а пост не становится «не вышел» и ждет новой версии."""
    cid = make_client(db)
    save(db, cid, OLD)
    user = consent(db, cid)
    aid = ready(db, cid, variants=[variant("tg", "От 150 000 рублей {{article_url}}")])
    v = db.scalar(select(ArticleVariant))
    c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=user, role="client", now=T0)
    db.commit()
    save(db, cid, NEW)
    plat, alerts = Platform(), Alerts()
    go(alerts=alerts, plat=plat, site=FakeChannel(plat), tg=FakeChannel(plat, channel="tg", auto=False))
    assert plat.calls == 0 and state(db, aid) == STOPPED and len(alerts) == 1
    p = pub(db, aid, "tg")
    assert (p.status, p.last_reason, p.alert_pending) == ("pending", "", False)


def test_post_price_changed_while_page_is_checked(db):
    cid = make_client(db)
    save(db, cid, OLD)
    user = consent(db, cid)
    aid = ready(db, cid, variants=[variant("tg", "От 150 000 рублей {{article_url}}")])
    v = db.scalar(select(ArticleVariant))
    c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=user, role="client", now=T0)
    db.commit()
    go()
    plat = Platform()

    def page(url):
        save(db, cid, NEW)
        return True

    publisher(Source(tg=FakeChannel(plat, channel="tg", auto=False)), FakeClock(), page_ok=page).run_once()
    assert plat.calls == 0 and pub(db, aid, "tg").status == "pending"


FREE = "Замер бесплатно"


def with_post(db, *posts, price=OLD, body="Как выбрать фасады кухни."):
    """Вышедшая статья без цен и согласованный пост к ней."""
    cid = make_client(db)
    save(db, cid, price)
    user = consent(db, cid)
    aid = ready(db, cid, body=body, variants=posts)
    assert go()[0].calls == 1
    return cid, aid, user


def accept_post(db, cid, aid, user):
    v = db.scalar(select(ArticleVariant).execution_options(populate_existing=True))
    assert c.approve_variant(db, cid, aid, "tg", v.content_sha256, user_id=user, role="client", now=T0)
    db.commit()


def send(db, aid):
    plat = Platform()
    go(tg=FakeChannel(plat, channel="tg", auto=False))
    p = pub(db, aid, "tg")
    return plat.calls, p.status, p.last_reason


def post(body, cover=None):
    return c.ImportedVariant(channel="tg", body=body + " {{article_url}}", content_sha256=sha(body), cover=cover)


STALE = (0, "failed", "price_changed")


@pytest.mark.parametrize("old,words", [
    (FREE, post("Замер бесплатный")), (OLD, post("Обойдется в 150000")),  # в новом брифе этих слов уже нет
    (OLD, post("Как выбрать", cover="kitchen: от 150000 руб")),
])
def test_post_is_judged_by_prices_it_was_accepted_with(db, old, words):
    cid, aid, user = with_post(db, words, price=old)
    accept_post(db, cid, aid, user)
    save(db, cid, "Замер 1 000 руб.")
    assert send(db, aid) == STALE


def test_post_added_after_article_went_out_is_guarded_and_replaceable(db):
    """Пост с ценой принят к вышедшей статье. Цена сменилась: он стоит, а новый пост с новой ценой уходит."""
    text = "Как выбрать фасады кухни."
    cid, aid, user = with_post(db)
    assert imp(db, cid, body=text, variants=[post("От 150 000 рублей")]).status == "unchanged"
    accept_post(db, cid, aid, user)
    save(db, cid, NEW)
    assert send(db, aid) == STALE
    assert imp(db, cid, body=text, variants=[post("От 170 000 рублей")]).status == "unchanged"
    assert db.scalar(select(ArticleVariant.price_sha)) == prices.price_sha({"price_note": NEW})
    accept_post(db, cid, aid, user)
    c.retry_failed(db, cid, pub(db, aid, "tg").id, user_id=user, role="admin", now=T0)
    db.commit()
    assert send(db, aid)[:2] == (1, "published")


def test_human_retry_confirms_price_until_next_change(db):
    """Сменилась другая цена, а в посте все верно: сотрудник нажал «Повторить», и пост идет. Новая смена остановит."""
    cid, aid, user = with_post(db, post("От 150 000 рублей"))
    accept_post(db, cid, aid, user)
    save(db, cid, OLD + "\nШкаф 30 000 руб.")
    assert send(db, aid) == STALE
    who = dict(user_id=user, role="admin", now=T0)
    c.retry_failed(db, cid, pub(db, aid, "tg").id, **who)
    db.commit()
    save(db, cid, NEW)
    assert send(db, aid) == STALE
    c.retry_failed(db, cid, pub(db, aid, "tg").id, **who)
    db.commit()
    assert send(db, aid)[:2] == (1, "published")


def test_retry_after_other_failure_does_not_confirm_price(db):
    cid, aid, user = with_post(db, post("От 150 000 рублей"))
    accept_post(db, cid, aid, user)
    p = pub(db, aid, "tg")
    p.status, p.last_reason = "failed", "http_400"
    db.commit()
    save(db, cid, NEW)
    c.retry_failed(db, cid, p.id, user_id=user, role="admin", now=T0)
    db.commit()
    assert send(db, aid) == STALE


def test_old_price_only_in_post_does_not_hold_article(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid, body="Как выбрать фасады кухни.", variants=[post("От 150 000 рублей")])
    save(db, cid, NEW)
    assert go()[0].calls == 1 and state(db, aid) == WAITING


def test_post_accepted_before_migration_gets_prices_at_next_import(db):
    cid, aid, user = with_post(db, post("От 150 000 рублей"))
    db.execute(update(ArticleVariant).values(price_sha=None))
    db.commit()
    imp(db, cid, body="Как выбрать фасады кухни.", variants=[post("От 150 000 рублей")])
    assert db.scalar(select(ArticleVariant.price_sha)) == prices.price_sha({"price_note": OLD})
    pub(db, aid, "tg").status = "published"
    db.execute(update(ArticleVariant).values(price_sha=None))
    db.commit()
    imp(db, cid, body="Как выбрать фасады кухни.", variants=[post("От 150 000 рублей")])
    assert db.scalar(select(ArticleVariant.price_sha)) is None  # вышедший пост не трогаем


def test_backfill_skips_post_whose_file_is_other(db):
    """Файл поста другой, но еще не принят: отпечаток по чужому тексту не ставим."""
    cid = make_client(db)
    save(db, cid, OLD)
    ready(db, cid, variants=[post("Как выбрать")])
    item = c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню", html="<p>к</p>", body_md=TEXT,
                             content_sha256=sha("x"), merge_sha="a" * 40, ymyl="нет",
                             variants=(post("От 150 000 рублей"),))
    c.note_prices(db, cid, art(db), item)
    assert db.scalar(select(ArticleVariant.price_sha)) is None


def test_author_post_replaces_server_one_with_its_prices(db):
    cid = make_client(db)
    save(db, cid, OLD)
    ready(db, cid, variants=[post("Как выбрать")])
    db.execute(update(ArticleVariant).values(origin="auto"))
    db.commit()
    imp(db, cid, variants=[post("От 150 000 рублей")])
    assert db.scalar(select(ArticleVariant.price_sha)) == prices.price_sha({"price_note": OLD})


@pytest.mark.parametrize("again", ["rewritten", "readmitted"])
def test_old_post_file_keeps_its_prices_when_article_is_accepted_anew(db, again):
    """Статью приняли по новым ценам, а файл поста прежний: в нем старая цена, и сам он не уходит."""
    cid = make_client(db)
    save(db, cid, OLD)
    user = consent(db, cid)
    aid = ready(db, cid, variants=[post("От 150 000 рублей")])
    save(db, cid, NEW)
    c.withdraw_article(db, cid, "kak-vybrat", now=T0)
    db.commit()
    body = "Кухня от 170 000 рублей." if again == "rewritten" else TEXT
    assert imp(db, cid, body=body, variants=[post("От 150 000 рублей")]).status == (
        "updated" if again == "rewritten" else "readmitted")
    assert art(db).price_sha == prices.price_sha({"price_note": NEW})
    assert db.scalar(select(ArticleVariant.price_sha)) == prices.price_sha({"price_note": OLD})
    approve(db, cid, aid)
    accept_post(db, cid, aid, user)
    assert go()[0].calls == 1
    assert send(db, aid) == STALE


@pytest.mark.parametrize("first", [(), (post("Как выбрать"),)])
def test_post_that_came_after_price_change_has_prices_of_its_article(db, first):
    """Статья вышла, цена сменилась, и лишь потом добавили или поправили пост: он написан по словам статьи."""
    cid, aid, user = with_post(db, *first, body=TEXT)
    save(db, cid, NEW)
    imp(db, cid, variants=[post("От 150 000 рублей")])
    accept_post(db, cid, aid, user)
    assert send(db, aid) == STALE
    c.retry_failed(db, cid, pub(db, aid, "tg").id, user_id=user, role="admin", now=T0)  # цену проверил человек
    db.commit()
    assert send(db, aid)[:2] == (1, "published")


def test_post_before_migration_gets_prices_with_new_article(db):
    cid = make_client(db)
    save(db, cid, OLD)
    ready(db, cid, variants=[post("От 150 000 рублей")])
    db.execute(update(ArticleVariant).values(price_sha=None))
    db.commit()
    imp(db, cid, body="Кухня от 170 000 рублей.", variants=[post("От 150 000 рублей")])
    assert db.scalar(select(ArticleVariant.price_sha)) == art(db).price_sha is not None


# ---------- запрос на изменение в репозитории сайта ----------

def awaiting(db, on=True):
    cid, aid, gh, env = opened(db, on=on)
    save(db, cid, OLD)
    db.get(Article, aid).price_sha = prices.price_sha({"price_note": OLD})
    db.commit()
    return cid, aid, gh, env


@pytest.mark.parametrize("on", [True, False])
def test_open_pr_with_old_price_is_not_merged(db, on):
    cid, aid, gh, env = awaiting(db, on)
    env.run(minutes=31)
    assert row(db, aid).last_reason == ("auto_merge_wait" if on else "awaiting_merge")
    save(db, cid, NEW)
    sent = len(env.alerts)
    for _ in range(3):
        env.run(hours=2)
        p = row(db, aid)
        assert (p.status, p.last_reason, p.needs_human) == ("awaiting", "price_changed_pr", True)
    assert gh.merges == [] and len(env.alerts) == sent + 1 and "сменились цены" in env.alerts[-1]
    assert p.merge_tries == c.MERGE_STOPPED
    assert articles_routes._pr_merged(p.last_reason) is False  # кабинет: PR открыт
    gh.merge(1)  # владелец сайта все же слил сам: статья вышла
    env.go_live()
    env.run(minutes=31)
    assert row(db, aid).status == "published"


def test_pr_already_waiting_for_human_keeps_its_reason(db):
    cid, aid, gh, env = awaiting(db, on=False)
    env.run(days=7, hours=1)
    assert row(db, aid).last_reason == "pr_open_7d"
    save(db, cid, NEW)
    sent = len(env.alerts)
    env.run(hours=1)
    assert row(db, aid).last_reason == "pr_open_7d" and len(env.alerts) == sent


def test_price_changed_right_before_merge(db):
    cid, aid, gh, env = awaiting(db)
    site = row(db, aid)
    at = env.clock() + timedelta(hours=2)
    with_price = P.Publisher._merge_allowed(env_publisher(), site, at)
    save(db, cid, NEW)
    assert with_price is not None and P.Publisher._merge_allowed(env_publisher(), site, at) is None


def env_publisher():
    return publisher(Source(), FakeClock())


# ---------- импорт ----------

def imported(db, tmp_path, **kw):
    cid = make_client(db, slug="kuhni")
    write(tmp_path, brief_sha=save(db, cid, OLD), body=TEXT + "\n", **kw)
    assert run_import(tmp_path)[0].status == "created"
    approve(db, cid, art(db).id)
    return cid


def outcome(tmp_path, **kw):
    return [(r.status, r.reason) for r in run_import(tmp_path, **kw)]


def test_import_of_same_file_after_price_change_stops_article(db, tmp_path, capsys):
    cid = imported(db, tmp_path)
    new = save(db, cid, NEW)
    assert outcome(tmp_path, dry_run=True) == [("refused", "price_changed")]
    assert state(db, art(db).id) == WAITING
    assert cli.main(["import-release", str(tmp_path / "content"), "--merge-sha", "b" * 40]) == 3
    assert "итого: refused 1, brief_stale 1" in capsys.readouterr().out
    assert state(db, art(db).id) == STOPPED
    # автор переписал статью по новым ценам
    write(tmp_path, brief_sha=new, body="Кухня стоит от 170 000 рублей.\n")
    assert outcome(tmp_path) == [("updated", "")]
    assert art(db).price_sha == prices.price_sha({"price_note": NEW}) and art(db).withdrawn_at is None


def test_import_after_other_brief_edit_changes_nothing(db, tmp_path):
    cid = imported(db, tmp_path)
    save(db, cid, OLD, tone="Просто")
    assert outcome(tmp_path) == [("skipped", "brief_stale_unchanged")]
    assert state(db, art(db).id) == WAITING


def test_rejected_article_does_not_call_human(db, tmp_path):
    """Клиент отказался от статьи: останавливать нечего, импорт из-за цен не краснеет."""
    cid = imported(db, tmp_path)
    db.execute(update(Article).values(status="rejected", approved_sha256=None))
    db.commit()
    save(db, cid, NEW)
    assert outcome(tmp_path) == [("skipped", "brief_stale_unchanged")]


def test_price_returned_brings_article_back(db, tmp_path):
    cid = imported(db, tmp_path)
    save(db, cid, NEW)
    run_import(tmp_path)
    assert outcome(tmp_path) == [("refused", "brief_stale")]
    save(db, cid, OLD)
    assert outcome(tmp_path) == [("readmitted", "withdrawn")]
    approve(db, cid, art(db).id)
    assert go(FakeClock(NOW + timedelta(days=30)))[0].calls == 1


@pytest.mark.parametrize("how,calls", [
    (("price",), 1), (("draft",), 0), (("draft", "back", "price"), 0), (("price", "draft"), 0),
    (("price", "file_removed"), 0), (("price", "back", "price"), 1)])
def test_auto_accepted_article_goes_out_after_price_returned(db, monkeypatch, how, calls):
    """Статью приняла система, но сайт не ответил; цены сменились и вернулись: после импорта система принимает ее снова.
    Снятую и по другой причине она сама не возвращает, в каком бы порядке это ни случилось."""
    from test_service_publication import activate

    cid = make_client(db)
    activate(db, monkeypatch, cid)
    save(db, cid, OLD)
    aid = imp(db, cid).article_id
    clock = FakeClock()
    assert go(clock, plat=Platform(script=["notsent"]))[0].calls == 1
    assert state(db, aid) == WAITING
    clock.advance(hours=2)
    for step in (*how, "back"):
        if step == "price":
            save(db, cid, NEW)
            assert go(clock)[0].calls == 0 and state(db, aid) == STOPPED
        elif step == "back":
            save(db, cid, OLD)
            assert imp(db, cid, now=clock()).status == "readmitted"
        else:
            c.withdraw_article(db, cid, "kak-vybrat", now=clock(), reason=step)
            c.withdraw_article(db, cid, "kak-vybrat", now=clock(), reason=step)  # каждый импорт событие не повторяет
            db.commit()
            log = db.scalars(select(AuditLog.detail["reason"].as_string())
                             .where(AuditLog.action == "article_withdrawn").order_by(AuditLog.id.desc())).all()
            assert log[0] == c.WITHDRAW_REASONS[step] and log.count(log[0]) == 1
    clock.advance(hours=24)
    assert go(clock)[0].calls == calls


@pytest.mark.parametrize("status", ["published", "awaiting", "unknown"])
def test_import_does_not_touch_started_article(db, tmp_path, status):
    cid = imported(db, tmp_path)
    p = pub(db, art(db).id)
    p.status, p.published_at = status, NOW
    db.commit()
    before = art(db).price_sha
    save(db, cid, NEW)
    assert outcome(tmp_path) == [("skipped", "brief_stale_unchanged")]
    assert state(db, art(db).id) == WAITING and art(db).price_sha == before


def test_articles_accepted_before_migration_keep_going(db, tmp_path):
    """После миграции отпечатка нет: ждущая статья выходит, ближайший импорт ставит цены этого дня ей и вышедшей."""
    cid = imported(db, tmp_path)
    write(tmp_path, name="02-vyshla.md", brief_sha=save(db, cid, OLD), body="Шкаф стоит 90 000 рублей.\n",
          title="Сколько стоит шкаф: таблица и расчет")
    run_import(tmp_path)
    out = art(db, "vyshla")
    pub(db, out.id).status = "published"
    db.execute(update(Article).values(price_sha=None))
    db.commit()
    save(db, cid, NEW)  # цена сменилась раньше, чем статья получила отпечаток
    assert outcome(tmp_path) == [("skipped", "brief_stale_unchanged")] * 2
    assert art(db).price_sha == art(db, "vyshla").price_sha == prices.price_sha({"price_note": NEW})
    assert state(db, art(db).id) == WAITING
    assert go(FakeClock(NOW + timedelta(days=30)))[0].calls == 1


def test_article_without_price_sha_goes_out_after_price_change(db):
    cid = make_client(db)
    save(db, cid, OLD)
    ready(db, cid)
    db.execute(update(Article).values(price_sha=None))
    db.commit()
    save(db, cid, NEW)
    assert go()[0].calls == 1


def test_price_sha_is_kept_until_article_is_accepted_anew(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    save(db, cid, NEW)
    old, new = prices.price_sha({"price_note": OLD}), prices.price_sha({"price_note": NEW})
    db.execute(update(Article).where(Article.id == ready(db, cid, slug="do-0170")).values(price_sha=None))
    assert imp(db, cid, slug="do-0170").status == "unchanged" and art(db, "do-0170").price_sha == new
    assert imp(db, cid).status == "unchanged" and art(db).price_sha == old
    c.withdraw_article(db, cid, "kak-vybrat", now=T0)
    db.commit()
    assert imp(db, cid).status == "readmitted" and art(db).price_sha == new
    assert state(db, aid) == ("in_review", False, False)


# ---------- ручная публикация ----------

def code(fn):
    with pytest.raises(c.ManualError) as e:
        fn()
    return e.value.code


def test_manual_text_with_old_price_is_not_given(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    rid = pub(db, aid).id
    who = dict(user_id=None, role="client", now=T0)
    save(db, cid, NEW)
    assert code(lambda: c.take_manual(db, cid, rid, **who)) == "price_changed"
    db.rollback()
    save(db, cid, OLD)
    take(db, cid, aid)
    save(db, cid, NEW)
    assert code(lambda: c.show_manual_text(db, cid, rid, secret=None, **who)) == "price_changed"
    assert code(lambda: c.mark_manual_published(db, cid, rid, url="https://kuhni.ru/a/", **who)) == "price_changed"
    db.rollback()
    save(db, cid, OLD)
    c.show_manual_text(db, cid, rid, secret=None, **who)
    db.commit()
    save(db, cid, NEW)
    # второй раз прежний текст не выдаем, а отметить уже вышедшее можно
    assert code(lambda: c.show_manual_text(db, cid, rid, secret=None, **who)) == "price_changed"
    assert c.mark_manual_published(db, cid, rid, url="https://kuhni.ru/a/", **who)


def test_import_leaves_article_whose_text_was_given_to_human(db, tmp_path):
    cid = imported(db, tmp_path)
    a = art(db)
    db.execute(update(Article).values(publish_after=None))
    db.commit()
    take(db, cid, a.id)
    c.show_manual_text(db, cid, pub(db, a.id).id, user_id=None, role="client", now=T0, secret=None)
    db.commit()
    save(db, cid, NEW)
    assert outcome(tmp_path) == [("skipped", "brief_stale_unchanged")]
    assert state(db, a.id) == WAITING


@pytest.mark.parametrize("post,given", [("От 150 000 рублей {{article_url}}", False),
                                        ("Как выбрать {{article_url}}", True)])
def test_manual_post_with_old_price_is_not_given(db, post, given):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid, variants=[variant("ok", post)])
    v = db.scalar(select(ArticleVariant))
    c.approve_variant(db, cid, aid, "ok", v.content_sha256, user_id=None, role="client", now=T0)
    site = pub(db, aid)
    site.status, site.url = "published", "https://kuhni.ru/kak-vybrat/"
    db.commit()
    save(db, cid, NEW)

    def show():
        return c.show_manual_text(db, cid, pub(db, aid, "ok").id, user_id=None, role="client", now=T0, secret=b"s" * 32)

    if given:
        assert "Как выбрать" in show().body
        return
    rid, who = pub(db, aid, "ok").id, dict(user_id=None, role="client", now=T0, secret=b"s" * 32)
    assert code(show) == "price_changed"
    assert code(lambda: c.mark_manual_published(db, cid, rid, url="https://ok.ru/x/1", **who)) == "price_changed"
    db.rollback()
    save(db, cid, OLD)
    show()
    db.commit()
    save(db, cid, NEW)
    assert code(show) == "price_changed"  # второй раз не выдаем, а отметить вышедший пост можно
    assert c.mark_manual_published(db, cid, rid, url="https://ok.ru/x/1", **who)


def test_paused_client_is_not_touched(db):
    cid = make_client(db)
    save(db, cid, OLD)
    aid = ready(db, cid)
    db.execute(update(Client).values(publishing_paused_at=T0))
    db.commit()
    save(db, cid, NEW)
    go()
    assert state(db, aid) == WAITING
    assert db.scalar(select(Publication.last_reason)) == ""
    assert db.scalar(text("SELECT count(*) FROM audit_log WHERE action = 'article_withdrawn'")) == 0


# ---------- вышедшие статьи с прежней ценой ----------

def out(db, slug="kuhni", site="https://kuhni.ru", body=TEXT, **kw):
    """Вышедшая статья клиента с ценой OLD: клиент, статья, строка публикации."""
    cid = make_client(db, slug=slug, site=site)
    save(db, cid, OLD)
    aid = ready(db, cid, body=body, **kw)
    p = pub(db, aid)
    p.status, p.url, p.published_at = "published", site + "/kak-vybrat/", T0
    db.commit()
    return cid, aid, p.id


def listed(db):
    db.expire_all()
    return old_prices.rows(db, old_prices.outdated(db, T0))


def test_published_article_with_old_price_is_listed(db):
    cid, aid, pid = out(db)
    ready(db, cid, slug="zhdet")  # ждет выхода: ее остановит публикатор, в списке ее нет
    assert listed(db) == [] and old_prices.queue(db, T0) == []
    save(db, cid, NEW + "\n\nЗамер бесплатно")
    row, = listed(db)
    assert {k: row[k] for k in ("id", "client_id", "site_url", "title", "url", "places", "brief_prices")} == {
        "id": str(pid), "client_id": str(cid), "site_url": "https://kuhni.ru", "title": "Как выбрать кухню",
        "url": "https://kuhni.ru/kak-vybrat/", "places": [TEXT], "brief_prices": [NEW, "Замер бесплатно"]}
    line, = old_prices.queue(db, T0)
    assert (line["client_id"], line["articles"]) == (cid, 1)
    assert row["since"] == line["since"].isoformat()
    assert go()[0].calls == 0  # на сайт не пишем: ждущую публикатор снял, вышедшую не трогает
    assert db.get(Article, aid, populate_existing=True).html == "<p>%s</p>" % TEXT
    save(db, cid, OLD)  # цены вернули
    assert listed(db) == []


@pytest.mark.parametrize("break_it", [
    lambda db, cid, p: setattr(p, "status", "failed"),
    lambda db, cid, p: db.execute(update(Article).values(price_sha=None)),
    lambda db, cid, p: setattr(db.get(Client, cid), "status", "suspended"),
])
def test_what_is_not_listed(db, break_it):
    cid, aid, pid = out(db)
    save(db, cid, NEW)
    assert len(listed(db)) == 1
    break_it(db, cid, db.get(Publication, pid))
    db.commit()
    assert listed(db) == []


def test_other_brief_edit_and_article_without_price_are_not_listed(db):
    cid, _, _ = out(db, body="Как выбрать фасады кухни.")
    save(db, cid, NEW)
    assert listed(db) == []
    other, _, _ = out(db, slug="sosed", site="https://sosed.ru")
    save(db, other, OLD, usp="Делаем за неделю")
    assert listed(db) == []


def test_all_prices_removed_from_brief(db):
    cid, _, pid = out(db)
    save(db, cid, "")
    row, = listed(db)
    assert (row["prices"], row["brief_prices"], row["places"]) == ("", [], [TEXT])
    old_prices.checked(db, cid, pid, "", user_id=None, now=T0)
    db.commit()
    assert listed(db) == []
    save(db, cid, OLD)  # цены вписали снова, а со страницы их убрали
    assert len(listed(db)) == 1


@pytest.mark.parametrize("check", [False, True])
def test_post_with_old_price_is_stopped_even_after_page_check(db, check):
    """«Цены верны» говорит о странице. Пост пишут из слов прежнего файла статьи: он по-прежнему не уходит."""
    cid, aid, pid = out(db)
    consent(db, cid)
    save(db, cid, NEW)
    if check:
        old_prices.checked(db, cid, pid, listed(db)[0]["prices"], user_id=None, now=T0)
        db.commit()
    imp(db, cid, variants=(variant("tg", body="Кухня от 150 000 руб. {{article_url}}"),))
    plat, clock = Platform(), FakeClock()
    for _ in range(2):
        go(clock, plat=plat, tg=FakeChannel(plat, channel="tg"))
        clock.advance(hours=1)
    assert plat.calls == 0 and pub(db, aid, "tg").last_reason.startswith("price_changed")


def test_last_of_two_checks_counts(db):
    cid, _, pid = out(db)
    for price in (NEW, "Кухня от 190 000 руб."):
        save(db, cid, price)
        old_prices.checked(db, cid, pid, listed(db)[0]["prices"], user_id=None, now=T0)
        db.commit()
        assert listed(db) == []
    save(db, cid, NEW)  # с первой отметкой цены совпали, но страницу сверяли позже, с другими
    assert len(listed(db)) == 1


@pytest.mark.parametrize("status,marked", [("published", True), ("awaiting", False), ("unknown", False)])
def test_price_sha_of_started_article_is_set_only_when_it_is_out(db, tmp_path, status, marked):
    cid = imported(db, tmp_path)
    pub(db, art(db).id).status = status
    db.execute(update(Article).values(price_sha=None))
    db.commit()
    save(db, cid, NEW)
    run_import(tmp_path)
    assert (art(db).price_sha is not None) is marked


def test_check_of_previous_release_does_not_count(db):
    """Отметку «вышло» отменили, статья вышла снова с тем же текстом: страница новая, прошлая проверка не о ней."""
    cid, _, pid = out(db)
    save(db, cid, NEW)
    old_prices.checked(db, cid, pid, listed(db)[0]["prices"], user_id=None, now=T0)
    db.get(Publication, pid).published_at = T0 + timedelta(days=1)
    db.commit()
    assert len(listed(db)) == 1


def test_queries_do_not_grow_with_clients(db):
    def queries():
        seen = []
        event.listen(db.get_bind(), "before_cursor_execute", hook := lambda *a: seen.append(a[2]))
        try:
            old_prices.rows(db, old_prices.outdated(db, T0))
            old_prices.queue(db, T0)
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", hook)
        return len(seen)

    counts = []
    for i in range(3):
        cid, _, _ = out(db, slug="k%d" % i, site="https://k%d.ru" % i)
        save(db, cid, NEW)
        db.expire_all()
        counts.append(queries())
    assert counts[0] == counts[2]


def test_rows_are_per_client_and_limited(db):
    one, _, first = out(db)
    two, _, second = out(db, slug="sosed", site="https://sosed.ru")
    save(db, one, NEW)
    db.execute(update(Brief).where(Brief.client_id == one).values(updated_at=T0))
    save(db, two, "Шкаф 90 000 руб.")
    db.execute(update(Brief).where(Brief.client_id == two).values(updated_at=T0 - timedelta(days=3)))
    db.commit()
    assert [(r["client_id"], r["brief_prices"]) for r in listed(db)] == [
        (str(two), ["Шкаф 90 000 руб."]), (str(one), [NEW])]  # давняя правка первой
    assert [r["id"] for r in old_prices.rows(db, old_prices.outdated(db, T0), limit=1)] == [str(second)]
    with pytest.raises(attention.DecisionError) as e:
        old_prices.checked(db, two, first, "", user_id=None, now=T0)
    assert (e.value.code, e.value.status) == ("not_found", 404)


def test_checked_article_returns_only_after_next_change(db):
    cid, aid, pid = out(db)
    old = prices.price_sha({"price_note": OLD})

    def check(seen):
        try:
            old_prices.checked(db, cid, pid, seen, user_id=None, now=T0)
            db.commit()
            return "ok"
        except attention.DecisionError as e:
            db.rollback()
            return e.code

    assert check(old) == "not_waiting"
    save(db, cid, NEW)
    seen = listed(db)[0]["prices"]
    save(db, cid, "Кухня от 190 000 руб.")  # клиент сменил цены, пока сотрудник смотрел страницу
    assert check(seen) == "prices_changed" and len(listed(db)) == 1
    save(db, cid, NEW)
    assert check(seen) == "ok" and listed(db) == []
    assert check(seen) == "not_waiting"
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_prices_checked"))
    assert (log.client_id, log.actor_role, log.object_id, log.detail) == (
        cid, "admin", str(aid), {"old": old, "new": seen})
    save(db, cid, OLD)  # страницу уже поправили под новую цену: возврат прежней это новая смена
    assert len(listed(db)) == 1


@pytest.mark.parametrize("text,found", [
    ("<h2>Цены</h2><p>Фасад &nbsp;&mdash; <b>от 150&nbsp;000</b> руб.</p><p>Просто текст.</p>",
     ["Фасад \u2014 от 150 000 руб."]),
    ("<table><tr><td>Кухня</td><td>170 000 руб.</td></tr><tr><td>Остров</td><td>80 000 руб.</td></tr></table>",
     ["Остров 80 000 руб.", "Кухня 170 000 руб."]),  # сначала число, которого в брифе нет
    ("<p>Стоимость 1000 руб.</p>" * 2 + "".join("<p>Вариант %d: %d000 руб.</p>" % (i, i) for i in range(2, 9)),
     ["Стоимость 1000 руб.", "Вариант 3: 3000 руб.", "Вариант 4: 4000 руб."]),
    ("<p>" + "а" * 400 + " 150 000 руб.</p>", ["а" * 300 + "..."]),
    ("", []),
])
def test_places(text, found):
    art_row = Article(title="Как выбрать кухню", meta_description=None, html=text)
    assert old_prices.places(art_row, {"price_note": NEW}) == found


def test_two_people_check_at_once(db):
    """Двое нажали «Цены верны» разом: второй ждет первого и видит, что решать уже нечего."""
    cid, _, pid = out(db)
    save(db, cid, NEW)
    seen = listed(db)[0]["prices"]
    got = []

    def second():
        with session_factory()() as other:
            try:
                old_prices.checked(other, cid, pid, seen, user_id=None, now=T0)
                other.commit()
                got.append("ok")
            except attention.DecisionError as e:
                got.append(e.code)

    old_prices.checked(db, cid, pid, seen, user_id=None, now=T0)
    t = threading.Thread(target=second)
    t.start()
    t.join(0.5)
    assert got == []
    db.commit()
    t.join(10)
    assert got == ["not_waiting"]


def test_withdrawal_before_system_acceptance_does_not_matter(db, monkeypatch):
    """Черновик сняли и вернули еще до принятия: система его приняла, и после возврата цен примет снова."""
    from test_service_publication import activate

    cid = make_client(db)
    activate(db, monkeypatch, cid)
    save(db, cid, OLD)
    imp(db, cid)
    c.withdraw_article(db, cid, "kak-vybrat", now=T0)
    db.commit()
    imp(db, cid)
    clock = FakeClock()
    assert go(clock, plat=Platform(script=["notsent"]))[0].calls == 1
    clock.advance(hours=2)
    save(db, cid, NEW)
    assert go(clock)[0].calls == 0
    save(db, cid, OLD)
    assert imp(db, cid, now=clock()).status == "readmitted"
    clock.advance(hours=24)
    assert go(clock)[0].calls == 1
