"""От согласованного плана до единственной публикации. Вместо автора готовый ответ, вместо сайта FakeChannel."""
import hashlib
import json
from datetime import UTC, datetime

from helpers import seal_baseline
from sqlalchemy import select
from test_content_input import git, give_ymyl, item_of, run
from test_publisher import FakeChannel, FakeClock, Platform, Source, approve, pub, publisher
from test_strategy_api import t
from test_strategy_generation_input import load_script, ready

from echo_api.database import session_factory
from echo_api.models import Article, Publication
from echo_api.publishing.importer import import_tree

ANSWER = """# Кухонный уголок для маленькой кухни: как снять размеры
Описание: Как измерить стены, проверить проход к столу и выбрать сторону короткой секции.

## Что измерить перед выбором

Нарисуйте кухню сверху и отметьте, куда открываются двери. Если вдоль стены идет труба,
измерьте расстояние от нее до края стола. Спинку вплотную к стене поставить не получится.

| Размер | Где измерить |
| --- | --- |
| Длина секции | От угла до дверного проема |
| Ширина прохода | От края стола до открытого ящика |

Обозначьте контур сиденья на полу малярной лентой. Проверьте, удобно ли выйти из-за стола,
когда соседнее место занято.
"""
QUEUE_NOW = int(datetime(2026, 12, 17, 9, tzinfo=UTC).timestamp())  # день набора тем, а не настоящее сегодня
QUERIES = ("кухонный уголок", "обеденный стол на кухню")  # первая в плане, вторая свободна


def test_approved_plan_to_fake_publication(web, db, gw, monkeypatch, tmp_path):
    _, cid = ready(web, db, gw, monkeypatch, t("кухонный уголок"))
    give_ymyl(db, cid)
    item = item_of(run(db))
    repo = tmp_path / "content-repo"
    directory = repo / "content" / item["slug"]
    directory.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")

    def commit():
        git(repo, "add", "content")
        git(repo, "commit", "-qm", "fixture")

    queue = load_script("content_queue")
    for name in ("brief-public.md", "site-pages.tsv"):
        (directory / name).write_text(item["files"][name], encoding="utf-8")
    commit()
    assert queue.build(repo, [], now=QUEUE_NOW)["next"]["action"] == "research"
    # Разбор чужих материалов ничего не нашел: набор тем идет дальше
    (directory / "research").mkdir()
    (directory / "research/2026-12.json").write_text(json.dumps({"schema": 1, "date": "2026-12-17", "generator": "fixture",
                                                                 "materials": [], "angles": []}), encoding="utf-8")
    commit()
    assert queue.build(repo, [], now=QUEUE_NOW)["next"]["action"] == "topics"
    # Имитируем поступление набора, уже согласованного в ready. Очередь читает из него версию брифа и запросы.
    brief_sha = hashlib.sha256(item["files"]["brief-public.md"].encode()).hexdigest()
    topics = directory / "topics"
    topics.mkdir()
    topic_set = {"brief_sha": brief_sha, "topics": [{"query": q} for q in QUERIES]}
    (topics / "2026-12-17.json").write_text(json.dumps(topic_set), encoding="utf-8")
    commit()
    assert queue.build(repo, [], now=QUEUE_NOW)["clients"][0]["reason"] == "waiting_plan"
    (directory / "plan.tsv").write_text(item["files"]["plan.tsv"], encoding="utf-8")
    commit()
    selected = queue.build(repo, [], now=QUEUE_NOW)["next"]
    assert selected["action"] == "articles" and selected["marked"] and selected["pending"] == 1

    writer = load_script("generate_articles")
    now = datetime(2026, 12, 10, 9, tzinfo=UTC)
    task = writer.prepare(repo, item["slug"], 1, None, today=now.date())
    [topic] = task["topics"]
    assert task["brief_sha"] == brief_sha[:12]
    task_path = tmp_path / "task.json"
    task_path.write_text(json.dumps(task), encoding="utf-8")
    answers = tmp_path / "answers"
    answers.mkdir()
    (answers / (topic["slug"] + ".md")).write_text(ANSWER, encoding="utf-8")
    result = writer.ingest(repo, task_path, answers, None, "fixture", "high", "https://example.invalid/test",
                           today=now.date())
    assert not [x["code"] for x in result["findings"] if x["level"] == "error"]
    assert result["files"] == [topic["file"]]
    commit()
    assert queue.build(repo, [], now=QUEUE_NOW)["clients"][0]["reason"] == "plan_done"  # в наборе есть свободная тема
    seal_baseline(db, cid)

    def deliver():
        return import_tree(session_factory(), item["slug"], directory, merge_sha="a" * 40, now=now)

    [report] = deliver()
    assert report.status == "created", report
    art = db.scalars(select(Article).where(Article.client_id == cid)).one()
    assert art.status == "in_review" and art.slug == topic["slug"]
    platform = Platform(["timeout_after_accept"])
    clock = FakeClock(now)
    worker = publisher(Source(site=FakeChannel(platform, target="shop.ru")), clock)
    worker.run_once()
    assert platform.calls == 0
    approve(db, cid, art.id, now=now)
    worker.run_once()
    assert platform.calls == 0  # до назначенной даты
    clock.advance(days=7)
    worker.run_once()
    assert pub(db, art.id).status == "unknown"
    clock.advance(minutes=11)
    worker.run_once()
    publication = pub(db, art.id)
    assert publication.status == "published" and publication.url.endswith("/" + art.slug + "/")
    assert publication.published_sha256 == art.html_sha256 == hashlib.sha256(art.html.encode()).hexdigest()
    assert deliver()[0].status == "unchanged"
    worker.run_once()
    assert platform.calls == platform.count() == 1
    assert db.scalars(select(Publication).where(Publication.article_id == art.id)).one().id == publication.id
