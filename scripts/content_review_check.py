"""Проверка снимка редакторского решения перед слиянием статьи. Сеть не используется."""
import argparse
import json
import re
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
SESSION = re.compile(r"https://claude\.ai/code/[A-Za-z0-9_-]+")


def check(snapshot):
    """Вернуть причины отказа. Метаданные должны быть получены проверяющим из текущего PR."""
    if not isinstance(snapshot, dict):
        return ["invalid_snapshot"]
    head = snapshot.get("head")
    if not isinstance(head, str) or not SHA.fullmatch(head):
        return ["invalid_head"]
    errors = []
    author = snapshot.get("author_session")
    reviewer = snapshot.get("review_session")
    commits = snapshot.get("commit_sessions")
    if not isinstance(author, str) or not SESSION.fullmatch(author):
        errors.append("unknown_author")
    if not isinstance(reviewer, str) or not SESSION.fullmatch(reviewer):
        errors.append("unknown_reviewer")
    if not isinstance(commits, list) or not commits or any(
        not isinstance(s, str) or not SESSION.fullmatch(s) for s in commits
    ):
        errors.append("unknown_commit_session")
    elif reviewer == author or reviewer in commits:
        errors.append("not_independent")
    if reviewer == author and "not_independent" not in errors:
        errors.append("not_independent")
    if snapshot.get("reviewed_sha") != head:
        errors.append("stale_review")
    if snapshot.get("verdict") != "пройдено":
        errors.append("review_not_passed")
    ci = snapshot.get("content_ci")
    if not isinstance(ci, dict) or ci.get("head_sha") != head or ci.get("status") != "completed" or ci.get("conclusion") != "success" or ci.get("workflow") != "content-ci.yml":
        errors.append("ci_not_passed_on_head")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="JSON со сведениями из текущего PR")
    args = parser.parse_args()
    try:
        errors = check(json.loads(args.snapshot.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        errors = ["invalid_snapshot"]
    print(" ".join(errors) if errors else "пройдено")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
