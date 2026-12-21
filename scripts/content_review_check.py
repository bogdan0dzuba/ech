"""Проверка перед слиянием статьи: независимый проверяющий, SHA итога и зеленый content-ci на вершине PR.

Запускает проверяющая сессия (docs/CONTENT-QUEUE-RUN.md, действие review). Скрипт сеть не вызывает: на вход идут ответы
API GitHub, сохраненные в файлы, поэтому сессии и SHA не переписываются руками.

    python3 -I content_review_check.py --pull pull.json --commits commits.json --runs runs.json \
        --review-session session_... --reviewed-sha <SHA итога> --verdict пройдено

Код 0 и слово «пройдено»: сливать можно. Код 1 и коды причин через пробел: сливать нельзя, действие по каждому коду в
docs/CONTENT-QUEUE-RUN.md, раздел 3. Строку сессии пишет сам автор коммита, учетная запись GitHub у всех сессий одна:
проверка ловит ошибку порядка, а не подделку.
"""
import argparse
import json
import re
from pathlib import Path

WORKFLOW = "content-ci.yml"
SHA = re.compile(r"[0-9a-f]{40}")
# session_X и cse_X это один и тот же идентификатор в разных местах платформы: сравнивается часть после приставки
SESSION = re.compile(r"(?:https://claude\.ai/code/)?(?:session|cse)_([A-Za-z0-9]{8,64})")
RUN = re.compile(r"run:[0-9]{1,20}")  # PR платного пути открывает Actions, а не сессия
TRAILER = re.compile(r"^Claude-Session:[ \t]*(\S+)[ \t]*$", re.MULTILINE)
BODY_SESSION = re.compile(r"https://claude\.ai/code/(?:session|cse)_[A-Za-z0-9]{8,64}(?![A-Za-z0-9])")


def session_id(value):
    """Идентификатор сессии Claude без приставки или None."""
    m = SESSION.fullmatch(value) if isinstance(value, str) else None
    return m.group(1) if m else None


def author_id(value):
    """Автором, кроме сессии, бывает запуск Actions платного пути (run:<номер>)."""
    return value if isinstance(value, str) and RUN.fullmatch(value) else session_id(value)


def ci_result(ci, head):
    """conclusion завершенного content-ci на head или None."""
    if (not isinstance(ci, dict) or ci.get("head_sha") != head or ci.get("status") != "completed"
            or ci.get("workflow") != WORKFLOW):
        return None
    return ci.get("conclusion")


def check(snapshot):
    """Причины отказа по снимку PR; пустой список значит, что статью можно сливать."""
    if not isinstance(snapshot, dict):
        return ["invalid_snapshot"]
    head = snapshot.get("head")
    if not isinstance(head, str) or not SHA.fullmatch(head):
        return ["invalid_head"]
    errors = []
    author = author_id(snapshot.get("author_session"))
    reviewer = session_id(snapshot.get("review_session"))
    raw = snapshot.get("commit_sessions")
    commits = [author_id(s) for s in raw] if isinstance(raw, list) else []
    if author is None:
        errors.append("unknown_author")
    if reviewer is None:
        errors.append("unknown_reviewer")
    if not commits or None in commits:
        errors.append("unknown_commit_session")
    elif author is not None and author not in commits:
        errors.append("author_not_in_commits")
    if reviewer is not None and (reviewer == author or reviewer in commits):
        errors.append("not_independent")
    if snapshot.get("reviewed_sha") != head:
        errors.append("stale_review")
    if snapshot.get("verdict") != "пройдено":
        errors.append("review_not_passed")
    if ci_result(snapshot.get("content_ci"), head) != "success":
        errors.append("ci_not_passed_on_head")
    return errors


def paid_run(pull, message):
    """Номер запуска платного пути (content-generate.yml): PR открыт токеном Actions, номер есть в ветке и в коммите."""
    if pull["user"]["login"] != "github-actions[bot]":
        return None
    number = pull["head"]["ref"].rsplit("/", 1)[-1]
    return f"run:{number}" if re.search(rf"запуск {re.escape(number)}(?![0-9])", message) else None


def collect(pull, commits, runs, review_session, reviewed_sha, verdict):
    """Снимок из ответов API: pulls/N, pulls/N/commits, runs по head_sha. Неполный или чужой ответ дает ValueError."""
    head = pull["head"]["sha"]
    if not commits or len(commits) != pull["commits"] or commits[-1]["sha"] != head:
        raise ValueError("список коммитов не соответствует вершине PR")
    sessions = []
    for commit in commits:
        message = commit["commit"]["message"]
        sessions += TRAILER.findall(message) or [paid_run(pull, message)]
    author = sessions[0]
    # открывший PR тоже автор, даже если коммиты сделала другая сессия
    sessions += BODY_SESSION.findall(pull.get("body") or "")
    done = [r for r in runs["workflow_runs"]
            if r["head_sha"] == head and r["path"].split("@")[0].rsplit("/", 1)[-1] == WORKFLOW]
    last = max(done, key=lambda r: r["run_number"], default=None)
    ci = last and {"workflow": WORKFLOW, "head_sha": last["head_sha"], "status": last["status"],
                   "conclusion": last["conclusion"]}
    return {"head": head, "author_session": author, "commit_sessions": sessions, "review_session": review_session,
            "reviewed_sha": reviewed_sha, "verdict": verdict, "content_ci": ci}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pull", required=True, type=Path, help="ответ pulls/<N>")
    ap.add_argument("--commits", required=True, type=Path, help="ответ pulls/<N>/commits?per_page=100")
    ap.add_argument("--runs", required=True, type=Path, help="ответ actions/workflows/content-ci.yml/runs?head_sha=<SHA>")
    ap.add_argument("--review-session", required=True, help="session_... проверяющей сессии")
    ap.add_argument("--reviewed-sha", required=True, help="SHA, на котором дан итог")
    ap.add_argument("--verdict", required=True, help="пройдено, доработка или заблокировано")
    a = ap.parse_args(argv)
    try:
        pull, commits, runs = (json.loads(p.read_text(encoding="utf-8")) for p in (a.pull, a.commits, a.runs))
        errors = check(collect(pull, commits, runs, a.review_session, a.reviewed_sha, a.verdict))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        errors = ["invalid_snapshot"]
    print(" ".join(errors) if errors else "пройдено")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
