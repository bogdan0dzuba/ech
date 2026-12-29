"""Доставки статей и блогов на многих клиентах: сколько занимает проход, когда ничего не менялось (Issue #634).

Настоящие импорт (`import_release`), выгрузка блогов (`echo_api.blog`) и `scripts/blog-deliver.sh` с настоящим
генератором. Подменены ssh, curl и проверка DNS: команды «сервера» выполняются здесь же, сети нет. Только новая тестовая
база. Файлы статей и блоги живут во временном каталоге и удаляются в конце."""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cabinet import ROOT, clear_libpq_environment, empty_database, guard_network, validate_url

MERGE = "b" * 40
BRIEF = "a" * 64
STUBS = {
    "ssh": 'while [ "$1" != echo ]; do shift; done; shift\n'
           'if [ "$1" = bash ]; then shift; exec bash "$@"; fi\nexec bash -c "$*"\n',
    "curl": 'url=${*: -1}; printf "<urlset><url><loc>%s</loc></url></urlset>" "${url%sitemap.xml}"\n',
    "dnscheck": "exit 0\n",
    "echoctl": 'cd "$LOAD_APP" && exec "$LOAD_PYTHON" -m echo_api.blog articles "$2"\n',
}


def body(client, n):
    """Статья обычного размера, около 7 КБ: разделы, списки, таблица и ссылки."""
    part = ("Абзац статьи %d клиента %d с обычным текстом, [ссылкой](https://load-%d.example/uslugi/) "
            "и **выделением**. " % (n, client, client)) * 4
    table = "| Услуга | Срок |\n|---|---|\n" + "| Работа | 2 дня |\n" * 6
    section = "## Раздел %d\n\n%s\n\n- первый пункт\n- второй пункт\n\n%s"
    return "\n\n".join(section % (k, part, table) for k in range(6))


def write_tree(root, clients, articles):
    for c in range(1, clients + 1):
        for n in range(1, articles + 1):
            month = root / ("load-%d" % c) / ("%d-%02d" % (2026 + (n - 1) // 60, 1 + ((n - 1) // 5) % 12))
            (month / "channels").mkdir(parents=True, exist_ok=True)
            meta = ("title: Статья %d о работе клиента\ndescription: Описание статьи %d\ndate: %s-%02d\n"
                    "status: published\nchannels: site, tg\nbrief_sha: %s\nymyl: нет\n"
                    % (n, n, month.name, 1 + n % 28, BRIEF[:12]))
            stem = "%02d-statya-%d" % (n, n)
            (month / (stem + ".md")).write_text("---\n" + meta + "---\n" + body(c, n), encoding="utf-8")
            (month / "channels" / (stem + ".tg.md")).write_text(
                "---\narticle: %s\nchannel: tg\n---\nАнонс статьи: {{article_url}}\n" % stem, encoding="utf-8")


def seed(raw, clients):
    from echo_api.models import BriefExport, Client, ClientBlog, Site

    with empty_database(raw) as db:
        for c in range(1, clients + 1):
            client = Client(slug="load-%d" % c, name="Клиент %d" % c)
            db.add(client)
            db.flush()
            db.add_all([
                Site(client_id=client.id, url="https://load-%d.example" % c),
                BriefExport(client_id=client.id, client_ref=str(client.id), sha=BRIEF, schema_version=1,
                            fields=["about"], recipient="ech-content", path="content/load-%d/brief-public.md" % c),
                ClientBlog(client_id=client.id, host="blog.load-%d.example" % c, verify_token="t" * 32, enabled=True,
                           verified_at=datetime.now(UTC) - timedelta(days=30))])


def publish(sessions):
    """Все статьи вышли в блог своего клиента."""
    from sqlalchemy import text

    with sessions() as db, db.begin():
        db.execute(text("UPDATE article SET status = 'approved', approved_sha256 = content_sha256"))
        db.execute(text(
            "UPDATE publication p SET status = 'published', target = 'blog:' || b.host, "
            "attempt_id = gen_random_uuid(), "
            "url = 'https://' || b.host || '/x/', published_at = now() - interval '10 days', "
            "attempt_started_at = now() - interval '10 days' FROM client_blog b "
            "WHERE b.client_id = p.client_id AND p.channel = 'site'"))


def clone(sessions, more):
    """Еще `more` клиентов с блогом и статьями: копии первого клиента, чтобы мерить выгрузку на большом числе блогов."""
    from sqlalchemy import text

    def copy(table, fields, source):
        return ("INSERT INTO %s SELECT (jsonb_populate_record(t, jsonb_build_object(%s))).* FROM %s" % (
            table, fields, source)).replace(":one", "(SELECT id FROM client WHERE slug = 'load-1')")

    who = "CROSS JOIN (SELECT id AS cid, slug FROM client WHERE slug LIKE 'more-%') c"
    with sessions() as db, db.begin():
        db.execute(text(copy("client", "'id', gen_random_uuid(), 'slug', 'more-' || n",
                             "client t CROSS JOIN generate_series(1, :more) n WHERE t.id = :one")), {"more": more})
        db.execute(text(copy("site", "'id', gen_random_uuid(), 'client_id', cid, "
                             "'url', 'https://' || c.slug || '.example'", "site t %s WHERE t.client_id = :one" % who)))
        db.execute(text(copy("client_blog", "'id', gen_random_uuid(), 'client_id', cid, 'host', "
                             "'blog.' || c.slug || '.example'", "client_blog t %s WHERE t.client_id = :one" % who)))
        db.execute(text("CREATE TEMP TABLE pair ON COMMIT DROP AS SELECT a.id AS old, gen_random_uuid() AS new, cid, "
                        "c.slug FROM article a %s WHERE a.client_id = :one".replace(
                            ":one", "(SELECT id FROM client WHERE slug = 'load-1')") % who))
        db.execute(text(copy("article", "'id', p.new, 'client_id', p.cid", "article t JOIN pair p ON p.old = t.id")))
        db.execute(text(copy("publication", "'id', gen_random_uuid(), 'article_id', p.new, 'client_id', p.cid, "
                             "'attempt_id', gen_random_uuid(), 'idempotency_key', gen_random_uuid()::text, "
                             "'target', 'blog:blog.' || p.slug || '.example'",
                             "publication t JOIN pair p ON p.old = t.article_id WHERE t.channel = 'site'")))
        db.execute(text("ANALYZE"))


def timed(title, action, **extra):
    started = time.perf_counter()
    got = action()
    print(json.dumps({"case": title, "seconds": round(time.perf_counter() - started, 2), **extra, **(got or {})},
                     ensure_ascii=False), flush=True)


def run_import(sessions, content):
    from collections import Counter

    from echo_api.publishing.importer import import_release

    with contextlib.redirect_stderr(io.StringIO()):
        got = import_release(sessions, content, merge_sha=MERGE, source="ext", topic_sets=True)
    return {"result": dict(Counter(r.status for reports in got.values() for r in reports))}


def run_blogs(work, export, blogs):
    """Один проход настоящего blog-deliver.sh; EXPORT содержит первые `blogs` клиентов."""
    data = json.loads(export.read_text(encoding="utf-8"))
    data["items"] = data["items"][:blogs]
    part = work / "part.json"
    part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "PATH": "%s:%s" % (work / "bin", os.environ["PATH"]), "EXPORT": str(part),
           "BLOGS_ROOT": str(work / "blogs"), "BLOG_CTL": str(work / "bin/echoctl"), "BLOG_VERIFY_SLEEP": "0",
           "BLOG_DNS_CHECK": str(work / "bin/dnscheck"), "LOAD_APP": str(ROOT / "app"), "LOAD_PYTHON": sys.executable}
    script = ["bash", str(ROOT / "scripts/blog-deliver.sh")]
    out = subprocess.run(script, env=env, capture_output=True, text=True)
    return {"code": out.returncode, "result": out.stdout.strip().splitlines()[-1]}


def run():
    clear_libpq_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=100)
    parser.add_argument("--articles", type=int, default=60)
    parser.add_argument("--blogs", type=int, default=20,
                        help="сколько блогов везти: первый проход идет секунды на блог")
    parser.add_argument("--export", type=int, default=0, help="сколько всего блогов в выгрузке (копии первого)")
    args = parser.parse_args()
    raw = os.environ.get("DATABASE_URL", "")
    validate_url(raw)
    guard_network()
    sys.path.insert(0, str(ROOT / "app"))
    from echo_api.database import session_factory

    os.environ.setdefault("ECHO_SERVER_IP", "192.0.2.10")
    seed(raw, args.clients)
    sessions = session_factory()
    size = {"clients": args.clients, "articles": args.clients * args.articles}
    with tempfile.TemporaryDirectory(prefix="echo-load-") as tmp:
        work = Path(tmp)
        content = work / "content"
        write_tree(content, args.clients, args.articles)
        size["entries"] = sum(1 for _ in content.rglob("*"))
        timed("импорт: первый", lambda: run_import(sessions, content), **size)
        timed("импорт: ничего не менялось", lambda: run_import(sessions, content), **size)
        publish(sessions)
        timed("импорт: все вышли, ничего не менялось", lambda: run_import(sessions, content), **size)
        (work / "bin").mkdir()
        (work / "blogs").mkdir()
        for name, text in STUBS.items():
            (work / "bin" / name).write_text("#!/usr/bin/env bash\n" + text, encoding="utf-8")
            (work / "bin" / name).chmod(0o755)
        export = work / "export.json"

        def take():
            with export.open("w", encoding="utf-8") as f:
                subprocess.run([sys.executable, "-m", "echo_api.blog", "export-all"], cwd=ROOT / "app", stdout=f,
                               check=True)
            return {"bytes": export.stat().st_size}

        timed("блоги: выгрузка настроек всех", take, **size)
        if args.export > args.clients:
            clone(sessions, args.export - args.clients)
            timed("блоги: выгрузка настроек всех", take, blogs=args.export, articles=args.export * args.articles)
        for title in ("блоги: первая доставка", "блоги: ничего не менялось"):
            timed(title, lambda: run_blogs(work, export, args.blogs), blogs=args.blogs)
    sessions.kw["bind"].dispose()


if __name__ == "__main__":
    run()
