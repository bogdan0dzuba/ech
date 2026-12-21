"""Локальная связка редактора. Сетевых вызовов и публикации нет."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import sqlite3
import subprocess

import content_review_check
import revision_feedback


class Blocked(ValueError):
    """Передача запрещена."""


@dataclass(frozen=True)
class Candidate:
    client: str
    article: str
    plan_sha: str
    brief_sha: str
    head_sha: str
    source: bytes
    author_session: str
    commit_sessions: tuple[str, ...]

    @property
    def content_sha(self):
        return hashlib.sha256(self.source).hexdigest()

    def context(self):
        return {"client": self.client, "article": self.article, "plan_sha": self.plan_sha,
                "brief_sha": self.brief_sha, "head_sha": self.head_sha,
                "content_sha": self.content_sha}


@dataclass(frozen=True)
class Handoff:
    candidate: Candidate
    reviewer_session: str


def validate(candidate):
    c = candidate
    if (not isinstance(c.client, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", c.client)
            or not isinstance(c.article, str)
            or not re.fullmatch(r"content/" + re.escape(c.client) +
                                r"/20[0-9]{2}-(?:0[1-9]|1[0-2])/[0-9]+-[a-z0-9-]+\.md", c.article)
            or not all(isinstance(x, str) and re.fullmatch(r"[0-9a-f]{64}", x)
                       for x in (c.plan_sha, c.brief_sha))
            or not isinstance(c.head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", c.head_sha)
            or not isinstance(c.source, bytes) or not c.source):
        raise Blocked("invalid_candidate")


def fresh(candidate, read_current):
    """Доверенный источник возвращает актуальный допущенный Candidate или None."""
    validate(candidate)
    current = read_current(candidate.client, candidate.article)
    if current is None or current != candidate:
        raise Blocked("stale_or_not_admitted")


def review_snapshot(candidate, reviewer, verdict, ci, reviewed_sha):
    return {"head": candidate.head_sha, "author_session": candidate.author_session,
            "commit_sessions": list(candidate.commit_sessions), "review_session": reviewer,
            "reviewed_sha": reviewed_sha, "verdict": verdict, "content_ci": ci}


def independent(candidate, reviewer, ci, verdict, reviewed_sha, verify_run=None, allow_revision=False):
    snapshot = review_snapshot(candidate, reviewer, verdict, ci, reviewed_sha)
    errors = content_review_check.check(snapshot)
    sessions = (candidate.author_session, *candidate.commit_sessions, reviewer)
    # Расширение #1110 для RouterAI. Идентификатор сам по себе не доказывает сессию.
    if any(isinstance(s, str) and s.startswith("routerai:") for s in sessions):
        roles = ("author", *("commit" for _ in candidate.commit_sessions), "reviewer")
        if (not candidate.commit_sessions or verify_run is None or any(
            not isinstance(s, str) or not (
                content_review_check.SESSION.fullmatch(s) or
                re.fullmatch(r"routerai:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", s)
            ) or verify_run(s, candidate.context(), role) is not True
            for s, role in zip(sessions, roles)
        )):
            raise Blocked("unverified_run")
        errors = [e for e in errors if e not in ("unknown_author", "unknown_reviewer", "unknown_commit_session")]
        if reviewer == candidate.author_session or reviewer in candidate.commit_sessions:
            errors.append("not_independent")
    if allow_revision and verdict == "доработка":
        errors = [e for e in errors if e != "review_not_passed"]
    if errors:
        raise Blocked(" ".join(errors))


def revision_request(candidate, reviewer, ci, review, read_current, repo, checker,
                     ledger, prepare, digest, *args, verify_run=None, **kwargs):
    """Коды проверяются повторно на исходнике штатным проверяющим."""
    fresh(candidate, read_current)
    if not isinstance(review, dict) or set(review) != {"context", "codes", "verdict", "reviewed_sha"}:
        raise Blocked("invalid_review")
    if review["context"] != candidate.context() or review["verdict"] != "доработка":
        raise Blocked("stale_review")
    independent(candidate, reviewer, ci, review["verdict"], review["reviewed_sha"], verify_run, allow_revision=True)
    findings = run_quality(repo, candidate, checker)
    codes = sorted({f.code for f in findings if f.file == candidate.article
                    and f.code in revision_feedback.GUIDANCE})
    context = candidate.context()
    requested = {**review["context"], "codes": review["codes"]}
    verified = {**context, "codes": codes}
    def prepare_target(*a, **kw):
        task = prepare(*a, **kw)
        matches = [t for t in task.get("topics", []) if t.get("file") == candidate.article]
        if len(matches) != 1:
            raise Blocked("target_path_changed")
        return task

    def prepare_checked(attempts):
        result = revision_feedback.prepare_revision(
            prepare_target, digest, context, requested, verified, attempts, *args, **kwargs)
        fresh(candidate, read_current)
        return result
    return ledger.reserve(candidate, prepare_checked)


class RevisionLedger:
    """Локальный счетчик на статью. Повтор одного исходника запрещен."""
    def __init__(self, path):
        self.path = str(path)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS revisions (client TEXT, article TEXT, "
                       "source TEXT, PRIMARY KEY(client, article, source))")

    def reserve(self, candidate, prepare):
        with sqlite3.connect(self.path, timeout=10) as db:
            db.execute("BEGIN IMMEDIATE")
            args = (candidate.client, candidate.article)
            count = db.execute("SELECT count(*) FROM revisions WHERE client=? AND article=?", args).fetchone()[0]
            if db.execute("SELECT 1 FROM revisions WHERE client=? AND article=? AND source=?",
                          (*args, candidate.content_sha)).fetchone():
                raise Blocked("already_requested")
            result = prepare(count)
            db.execute("INSERT INTO revisions VALUES (?, ?, ?)", (*args, candidate.content_sha))
            return result


def checkout_head(root):
    """Только чистая локальная копия указанного коммита."""
    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(root), *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise Blocked("checkout_unavailable") from exc
    if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
        raise Blocked("checkout_root_mismatch")
    head = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise Blocked("dirty_checkout")
    return head


def run_quality(repo, candidate, checker):
    """Запустить штатный check_articles.run на рабочем дереве с проверкой байтов."""
    validate(candidate)
    root = Path(repo).resolve()
    path = root / candidate.article
    if not path.resolve().is_relative_to(root) or not path.is_file() or path.read_bytes() != candidate.source:
        raise Blocked("source_mismatch")
    try:
        subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", "--", candidate.article],
                       check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Blocked("untracked_source") from exc
    if checkout_head(root) != candidate.head_sha:
        raise Blocked("checkout_mismatch")
    findings = checker.run(root / "content", changed={candidate.article}, repo=root,
                           added={candidate.article})
    if path.read_bytes() != candidate.source or checkout_head(root) != candidate.head_sha:
        raise Blocked("source_changed")
    return findings


def handoff(candidate, reviewer, ci, review, read_current, repo, checker, verify_run=None):
    """Вернуть неизменяемую передачу публикатору после редактора и проверки качества."""
    fresh(candidate, read_current)
    if not isinstance(review, dict) or set(review) != {"context", "verdict", "reviewed_sha", "checked_codes"}:
        raise Blocked("invalid_review")
    if review["context"] != candidate.context() or review["verdict"] != "пройдено":
        raise Blocked("stale_or_unapproved_review")
    independent(candidate, reviewer, ci, review["verdict"], review["reviewed_sha"], verify_run)
    findings = run_quality(repo, candidate, checker)
    if any(f.level == "error" for f in findings):
        raise Blocked("quality_failed")
    if any(f.level not in ("error", "review", "warning") for f in findings):
        raise Blocked("unknown_quality_level")
    checked = review["checked_codes"]
    if (not isinstance(checked, list) or any(not isinstance(code, str) for code in checked)
            or not {f.code for f in findings if f.level == "review"} <= set(checked)):
        raise Blocked("unreviewed_findings")
    # Вердикт редактора включает ручную проверку замечаний уровня review.
    fresh(candidate, read_current)
    return Handoff(candidate, reviewer)
