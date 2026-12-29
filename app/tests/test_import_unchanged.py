"""Импорт не разбирает заново статьи, в которых ничего не менялось (Issue #634, A9-14, A12-08).

Главное правило: короткий путь (`unchanged.settled`) отвечает только там, где полный ничего бы не изменил, и отвечает
то же самое. Поэтому каждый случай сравнивается с полным путем на той же базе: где короткий отказался, полный обязан
что-то записать или ответить иначе, иначе условие лишнее.
"""
import shutil
from datetime import timedelta

import pytest
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.orm import sessionmaker
from test_article_media import ALT, png_bytes
from test_article_prices import NEW, OLD, TEXT, save
from test_publisher import make_client
from test_publishing_import import NOW, card, export_brief, run_import, write, write_variant

from echo_api import service_hold
from echo_api.database import get_engine
from echo_api.models import Article, ArticleMedia, ArticleVariant, AuditLog, Base, BriefExport, Client, Publication
from echo_api.publishing import importer, unchanged

BODY = TEXT + "\n\n![%s](01-kak-vybrat.media/schema.png)\n" % ALT


class World:
    """Статья с картинкой и ценой, вышедший пост tg и ждущий человека пост vk с ценой."""

    def __init__(self, db, root, site):
        self.db, self.root = db, root
        self.cid = make_client(db, slug="kuhni")
        self.brief_sha = save(db, self.cid, OLD)[:12]
        self.file = self.article()
        self.tg = write_variant(self.file)
        self.vk = write_variant(self.file, "vk", TEXT + " {{article_url}}", format="oshibka")
        self.png = self.file.parent / "01-kak-vybrat.media" / "schema.png"
        self.png.parent.mkdir()
        self.png.write_bytes(png_bytes())
        assert [r.status for r in run_import(root)] == ["created"]
        db.execute(update(Publication).where(Publication.channel == "tg").values(status="published"))
        db.execute(update(Publication).where(Publication.channel == "site").values(status=site))
        db.commit()

    def article(self, body=BODY, **over):
        return write(self.root, body=body, brief_sha=self.brief_sha, channels="site, tg", **over)

    def sql(self, statement):
        self.db.execute(statement)
        self.db.commit()


@pytest.fixture(params=["published", "pending"])
def world(db, tmp_path, request):
    return World(db, tmp_path, request.param)


def dump(db):
    """Все строки всех таблиц."""
    db.rollback()
    return {t.fullname: sorted(map(str, db.execute(t.select()).all())) for t in Base.metadata.sorted_tables}


def same_brief(w):
    pass


def new_brief(w):
    save(w.db, w.cid, OLD, services="Шкафы")


def someone_elses_post(w):
    """Собранный сервером анонс, которого в каталоге нет."""
    w.vk.unlink()
    w.sql(update(ArticleVariant).where(ArticleVariant.channel == "vk").values(origin="auto"))


def started_post_of_old_format(w):
    w.sql(update(ArticleVariant).where(ArticleVariant.channel == "tg").values(format="chek", price_sha=None))


@pytest.mark.parametrize("change,answer", [
    (same_brief, ("unchanged", "")), (new_brief, ("skipped", "brief_stale_unchanged")),
    (someone_elses_post, ("unchanged", "")), (started_post_of_old_format, ("unchanged", ""))])
@pytest.mark.parametrize("dry_run", [False, True])
def test_short_answer_is_the_full_one(world, monkeypatch, change, answer, dry_run):
    change(world)
    monkeypatch.setattr(importer, "parse_article", lambda *a: pytest.fail("файл разобран полностью"))
    before = dump(world.db)
    (short,) = run_import(world.root, dry_run=dry_run)
    assert (short.status, short.reason) == answer and dump(world.db) == before
    monkeypatch.undo()
    monkeypatch.setattr(unchanged, "settled", lambda *a, **kw: {})
    assert run_import(world.root, dry_run=dry_run) == [short]
    assert dump(world.db) == before


VK, TG = ArticleVariant.channel == "vk", ArticleVariant.channel == "tg"


def cap_of_a_full_month(w):
    """Статью когда-то приняли в другой месяц, а в месяце файла места нет."""
    write(w.root, name="02-drugaya.md", brief_sha=w.brief_sha)
    run_import(w.root)
    w.sql(update(Client).values(strategy_month_override=1, strategy_month_override_reason="тест",
                                 strategy_month_override_at=NOW))
    w.sql(update(Article).where(Article.slug == "kak-vybrat").values(publish_after=NOW - timedelta(days=60)))


def renamed_with_pictures(w):
    """Файл, посты и каталог картинок переименованы, а ссылка на картинку в тексте прежняя."""
    w.sql(update(Publication).values(status="published"))
    for old in sorted(w.file.parent.rglob("01-kak-vybrat*")):
        old.rename(old.with_name(old.name.replace("01-", "02-")))
    w.file = w.file.with_name("02-kak-vybrat.md")


def not_from_import(w):
    w.sql(update(Article).values(source="api"))
    new_brief(w)


CHANGES = {
    "текст": lambda w: w.article(BODY + "\nНовое.\n"),
    "черновик": lambda w: w.article(status="draft"),
    "картинка": lambda w: w.png.write_bytes(png_bytes(color=(1, 2, 3))),
    "лишняя картинка": lambda w: (w.png.parent / "b.png").write_bytes(png_bytes()),
    "нет каталога картинок": lambda w: shutil.rmtree(w.png.parent),
    "пост вышел, а файл другой": lambda w: write_variant(w.file, body="Другой: {{article_url}}"),
    "пост ждет, а файл другой": lambda w: write_variant(w.file, "vk", "Другой: {{article_url}}"),
    "пост убрали": lambda w: w.vk.unlink(),
    "пост из поля channels убрали": lambda w: w.tg.unlink(),
    "пост добавили": lambda w: write_variant(w.file, "ok"),
    "вторая статья с тем же slug": lambda w: write(w.root, name="02-kak-vybrat.md", brief_sha=w.brief_sha),
    "снята": lambda w: w.sql(update(Article).values(withdrawn_at=NOW)),
    "текст для каналов потерян": lambda w: w.sql(update(Article).values(body_md="")),
    "картинки потеряны": lambda w: w.sql(delete(ArticleMedia)),
    "нет записи о версии": lambda w: w.sql(delete(AuditLog)),
    "нет цен статьи": lambda w: w.sql(update(Article).values(price_sha=None)),
    "нет цен поста": lambda w: w.sql(update(ArticleVariant).where(VK).values(price_sha=None)),
    "нет формата поста": lambda w: w.sql(update(ArticleVariant).where(VK).values(format=None)),
    "на месте поста анонс сервера": lambda w: w.sql(update(ArticleVariant).where(VK).values(origin="auto")),
    "бриф не выгружали": lambda w: w.sql(delete(BriefExport)),
    "месяц полон": cap_of_a_full_month,
    "переименован вместе с картинками": renamed_with_pictures,
    "статья не из импорта при новом брифе": not_from_import,
}


@pytest.mark.parametrize("name", CHANGES)
def test_everything_else_goes_the_full_way(world, name):
    """Короткий путь молчит, а полный отвечает не «без изменений» или пишет в базу: каждое условие нужно."""
    world.db.commit()
    CHANGES[name](world)
    before = dump(world.db)
    short = unchanged.settled(world.db, world.cid, world.root / "content" / "kuhni",
                              importer.article_files(world.root / "content" / "kuhni"),
                              {"kak-vybrat"} if name.startswith("вторая") else {}, on=NOW.date())
    assert world.file not in short
    first = run_import(world.root)[0]
    assert (first.status, first.reason) != ("unchanged", "") or dump(world.db) != before


def test_new_prices_stop_only_the_article_that_is_not_out(world, monkeypatch):
    """Цены в брифе сменились: ждущую статью полный путь снимает, вышедшую не трогает и заново не разбирает."""
    save(world.db, world.cid, NEW)
    parse, parsed = importer.parse_article, []
    monkeypatch.setattr(importer, "parse_article", lambda *a: parsed.append(1) or parse(*a))
    (got,) = run_import(world.root)
    site = world.db.scalar(select(Publication.status).where(Publication.channel == "site"))
    assert (got.status, got.reason) == {"published": ("skipped", "brief_stale_unchanged"),
                                        "pending": ("refused", "price_changed")}[site]
    assert bool(parsed) == (site == "pending")


def test_held_and_unpaid_clients_are_not_answered_shortly(world, monkeypatch):
    monkeypatch.setattr(unchanged.work_access, "allows", lambda *a, **kw: False)
    assert [(r.status, r.reason) for r in run_import(world.root)] == [("skipped", "work_unavailable")]
    monkeypatch.undo()
    calls = []

    def later(db, client_id):  # остановка наступила после начала импорта
        calls.append(1)
        return "hold" if len(calls) > 1 else None

    monkeypatch.setattr(service_hold, "service_hold", later)
    assert [(r.status, r.reason) for r in run_import(world.root)] == [("skipped", "service_hold")]


def test_failure_of_one_client_does_not_stop_the_others(world):
    """Испорченный бриф одного клиента: его файлы получают ошибку, соседа импорт доводит до конца."""
    from echo_api.models import Brief

    world.db.commit()
    world.sql(update(Brief).values(data={"services": 5}))
    other = make_client(world.db, slug="sosed", site="https://sosed.ru")
    export_brief(world.db, other, slug="sosed")
    near = world.root / "content" / "sosed" / "2026-12" / "01-kak-vybrat.md"
    near.parent.mkdir(parents=True)
    near.write_text(card() + "Текст статьи соседа.", encoding="utf-8")
    got = importer.import_release(sessionmaker(bind=get_engine()), world.root / "content", merge_sha="c" * 40)
    assert [r.status for r in got["kuhni"]] == ["error"] and [r.status for r in got["sosed"]] == ["created"]


def test_neighbor_with_the_same_file_does_not_count(world, tmp_path):
    """Статья того же имени и текста у соседа ничего не говорит о статье клиента."""
    other = make_client(world.db, slug="sosed", site="https://sosed.ru")
    export_brief(world.db, other, slug="sosed")
    root = world.root / "content" / "kuhni"
    assert unchanged.settled(world.db, other, root, importer.article_files(root), {}, on=NOW.date()) == {}


def test_number_of_queries_does_not_grow_with_articles(world):
    def queries():
        n, engine = [], get_engine()
        event.listen(engine, "before_cursor_execute", lambda *a: n.append(1))
        try:
            got = importer.import_tree(sessionmaker(bind=engine, expire_on_commit=False), "kuhni",
                                       world.root / "content" / "kuhni", merge_sha="b" * 40, now=NOW)
        finally:
            engine.dispose()
        assert {r.status for r in got} == {"unchanged"}
        return len(n)

    one = queries()
    for i in range(2, 12):
        write(world.root, name="%02d-tema-%d.md" % (i, i), brief_sha=world.brief_sha, body="Текст %d.\n" % i)
    run_import(world.root)
    world.sql(update(Publication).where(Publication.channel == "site").values(status="published"))
    assert queries() == one
    assert world.db.scalar(text("SELECT count(*) FROM article")) == 11
