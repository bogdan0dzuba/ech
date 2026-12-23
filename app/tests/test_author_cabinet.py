import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from helpers import sign_in
from sqlalchemy import select
from test_brief_public import H
from test_content_input import give_ymyl, item_of, run
from test_strategy_api import admin_import, setup_site, sign_boss, t, topics_body
from test_strategy_generation_input import load_script

from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import Article
from echo_api.publishing.importer import import_tree


def test_local_author_text_in_cabinet(web, db, gw, monkeypatch, tmp_path):
    sign_in(web)
    cid = setup_site(web, db)
    r = web.put(
        "/api/brief",
        json={
            "data": {
                "company": "Учебная мастерская Лист",
                "services": "Занятия по изготовлению бумажных макетов",
                "regions": "Учебный город",
                "facts": "Листовой картон, линейка, карандаш, безопасные ножницы. "
                    "Перед сгибанием линии отмечают по шаблону. Детали соединяют бумажными клапанами.",
            }
        },
        headers=H,
    )
    assert r.status_code == 200, r.text
    boss = sign_boss(gw, monkeypatch)
    assert (
        admin_import(
            boss,
            cid,
            topics_body(
                db,
                cid,
                t(
                    "пробная сборка бумажного макета",
                    intent="обучение",
                    asset="порядок проверки развертки на пробной сборке",
                ),
            ),
        ).status_code
        == 201
    )
    assert (
        boss.put(
            f"/api/admin/clients/{cid}/strategy-month", json={"month_articles": 5, "reason": "учебный план"}, headers=H
        ).status_code
        == 200
    )
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    r = web.post("/api/strategy/approve", json={"version": s["version"], "plan_sha": s["plan_sha"]}, headers=H)
    assert r.status_code == 200, r.text
    assert (
        boss.post(f"/api/admin/clients/{cid}/slug", json={"slug": "uchebnaya-masterskaya"}, headers=H).status_code
        == 200
    )
    base = f"/api/admin/clients/{cid}/brief-public"
    sha = boss.get(base).json()["full_sha"]
    assert boss.post(base + "/approve", json={"sha": sha}, headers=H).status_code == 200
    give_ymyl(db, cid)
    item = item_of(run(db), "uchebnaya-masterskaya")
    assert item is not None
    repo = tmp_path / "repo"
    directory = repo / "content" / item["slug"]
    directory.mkdir(parents=True)
    for name, body in item["files"].items():
        (directory / name).write_bytes(body.encode())
    brief_sha = hashlib.sha256((directory / "brief-public.md").read_bytes()).hexdigest()
    assert brief_sha == sha
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    out = tmp_path / "out"

    def command(*args):
        return subprocess.run([sys.executable, "-E", "-s", *map(str, args)], check=True, capture_output=True, text=True)

    command(
        scripts / "generate_articles.py",
        "prepare",
        "--repo",
        repo,
        "--client",
        item["slug"],
        "--max-articles",
        "1",
        "--out",
        out,
    )
    task = (out / "task.md").read_text()
    assert brief_sha[:12] in task and "пробная сборка бумажного макета" in task
    topic = json.loads((out / "task.json").read_text())["topics"][0]
    answers = tmp_path / "answers"
    answers.mkdir()
    (answers / (topic["slug"] + ".md")).write_bytes(
        (Path(__file__).parent / "fixtures" / "author_workshop_answer.md").read_bytes()
    )
    command(
        scripts / "generate_articles.py",
        "ingest",
        "--repo",
        repo,
        "--task",
        out / "task.json",
        "--answers",
        answers,
        "--model",
        "GPT-6 Luna",
        "--effort",
        "high",
        "--thread-url",
        "https://example.invalid/local/gpt6-luna",
        "--out",
        out,
    )
    command(scripts / "check_articles.py", "--repo", repo, "--config", scripts.parent / "content/quality.toml")
    [path] = directory.glob("*/*.md")
    raw = path.read_text()
    assert "brief_sha: " + brief_sha[:12] in raw
    [report] = import_tree(session_factory(), item["slug"], directory, merge_sha="a" * 40,
                           now=datetime(2026, 12, 10, 9, tzinfo=UTC))  # месяц плана из образца, не от сегодня
    assert report.status == "created", report
    db.expire_all()
    art = db.scalar(select(Article).where(Article.client_id == cid, Article.slug == path.stem.split("-", 1)[1]))
    assert art is not None and art.status == "in_review"
    answer = (Path(__file__).parent / "fixtures" / "author_workshop_answer.md").read_text()
    expected_body = load_script("generate_articles").parse_answer(answer)[2]
    assert art.body_md.strip() == expected_body.strip()
    response = web.get(f"/api/articles/{art.id}", headers=H)
    assert response.status_code == 200
    payload = response.json()
    from echo_api.articles_routes import blocks_of

    assert payload["status"] == "in_review" and payload["blocks"] == blocks_of(art.html)
    gw.info = y.YandexUser("8008", "other", "Другой")
    other = TestClient(app, follow_redirects=False)
    sign_in(other, "code-other")
    assert other.put("/api/site", json={"url": "other.example", "engine": "wordpress"}, headers=H).status_code == 200
    assert other.get(f"/api/articles/{art.id}", headers=H).status_code == 404
    print(
        "status",
        payload["status"],
        "brief",
        brief_sha,
        "body",
        hashlib.sha256(art.body_md.encode()).hexdigest(),
        "foreign 404",
    )
