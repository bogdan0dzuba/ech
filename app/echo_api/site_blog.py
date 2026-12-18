"""Решение по файлам блога echo-ai.tech перед выкладкой (решение 895, часть 5а; docs/SITE-REPO-ISOLATION.md, раздел 3).

Статьи echo-ai.tech лежат в закрытом репозитории `echo-ai-blog`, куда пишет приложение Echo AI в GitHub. Утекший ключ
приложения мог бы положить в `main` чужой текст, подменить или удалить статью. Поэтому на сайт выходит не вершина
репозитория, а перечень файлов «путь, blob SHA», где каждый файл решен отдельно против выложенного перечня:

- файл с тем же blob SHA, что выложен по этому пути, выходит без нового решения;
- новый или измененный файл выходит, только если его blob SHA совпал с нашей публикацией этой статьи (клиент,
  к которому репозиторий привязан по номеру, то есть подключением приложением: у ключа клиента номер не хранится;
  канал `site`, `publication.repo_blob_sha`, путь по формату клиента, статья не снята, удаление этой версии
  человек не одобрял) или человек одобрил именно этот переход «выложенная версия -> версия вершины»
  (`repo_blob_approval`, state approved);
- удаление выходит, только если наша статья с этим путем снята (`article.withdrawn_at`) или одобрено удаление
  именно выложенной версии;
- остальное держится: в дерево сборки идет выложенная версия (новый файл не идет, удаленный возвращается), а в
  `repo_blob_approval` пишется строка `pending` (очередь «Ждет решения»).

Текст файлов сюда не приходит: только пути и blob SHA (`git ls-tree`). Разбор статей делает задание без секретов.

Команды (stdin текст, stdout одна строка JSON, вызывает `echo-ctl site-blog-decide` и `site-live-set`):
  decide  строки `D <blob> <путь>` (выложенный перечень) и `H <blob> <путь>` (вершина); пишет pending, код 0
  verify  строки `D <blob> <путь>` (выложенный перечень) и `M <blob> <путь>` (перечень сборки); код 0 годен, 4 нет
Код 3: решение невозможно (репозиторий привязан к нескольким клиентам), выкладка остается на прежнем перечне.
Код 2: неверный ввод.
"""
import hashlib
import json
import re
import sys
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from echo_api import gh_guard
from echo_api.models import Article, Publication, RepoAccess, RepoBlobApproval, Site, now
from echo_api.publishing.repo_format import FormatError, RepoFormat

# закрытый репозиторий статей echo-ai.tech `bogdan0dzuba/echo-ai-blog` (тот же номер разрешен в gh_guard)
REPO_ID = 1502175425
assert REPO_ID in gh_guard.DEFAULT_ALLOWED_REPOS
# файл статьи блога: только эти пути собирает site/build.mjs (BLOG_DIR=blog), остальное в выкладку не идет
PATH_RE = re.compile(r"^blog/[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
MAX_PATH = 150
BLOB_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_LINES = 5000
MAX_NEW_PENDING = 100   # новых строк «Ждет решения» за один круг: поток чужих правок не раздувает очередь
OUR_STATUSES = ("awaiting", "published")
NEW, EDIT, DELETE = "new", "edit", "delete"


class InputError(ValueError):
    pass


class Ambiguous(RuntimeError):
    pass


def blog_path(path: str) -> bool:
    return len(path) <= MAX_PATH and bool(PATH_RE.match(path))


def parse_lines(text: str, kinds: tuple[str, ...]) -> dict[str, dict[str, str]]:
    """Строки `K <blob> <путь>`; пути вне блога (README, .echo-ai.json, workflow) пропускаются молча, повтор пути или
    чужая строка это отказ. Возвращает {K: {путь: blob}}."""
    out: dict[str, dict[str, str]] = {k: {} for k in kinds}
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > 2 * MAX_LINES:
        raise InputError("too_many_lines")
    for line in lines:
        parts = line.split(" ")
        if len(parts) != 3 or parts[0] not in kinds or not BLOB_RE.match(parts[1]) or not parts[2]:
            raise InputError("bad_line")
        kind, blob, path = parts
        if not blog_path(path):
            continue
        if path in out[kind]:
            raise InputError("duplicate_path")
        out[kind][path] = blob
    return out


def manifest_text(files: dict[str, str]) -> str:
    """Перечень «blob путь» по порядку путей: его sha1 и есть хеш выложенного блога (имя сборки, site-version.txt)."""
    return "".join("%s %s\n" % (files[p], p) for p in sorted(files))


def manifest_hash(files: dict[str, str]) -> str:
    return hashlib.sha1(manifest_text(files).encode()).hexdigest()


@dataclass
class Facts:
    """Что известно базе: наши файлы, снятые пути, одобрения. client_id None: репозиторий ни к кому не привязан."""
    client_id: object = None
    ours: dict[str, str] = field(default_factory=dict)   # путь -> blob SHA нашей публикации
    withdrawn: set[str] = field(default_factory=set)
    # одобренные переходы (путь, выложенный blob или "" для нового файла, blob вершины или "" для удаления);
    # отклоненные не нужны: удержанное держится и так, а в pending они не возвращаются (record_held)
    approved: set[tuple[str, str, str]] = field(default_factory=set)
    # когда одобрен переход (решение человека): возврат версии, удаление которой человек одобрил, выходит, только если
    # возврат одобрен позже удаления (Issue #993, Ж8); нет времени у обоих: возврат держится
    approved_at: dict[tuple[str, str, str], float] = field(default_factory=dict)

    def approval_time(self, key: tuple[str, str, str]) -> float | None:
        return self.approved_at.get(key, 0.0) if key in self.approved else None

    def arrival_time(self, path: str, blob: str) -> float | None:
        """Позднее одобрение перехода файла path к версии blob (возврат, правка); None: так версия не приходила."""
        times = [self.approved_at.get(k, 0.0) for k in self.approved if k[0] == path and k[2] == blob]
        return max(times) if times else None

    def digest(self) -> str:
        """Хеш решений: меняется при новой публикации, снятии статьи и решении человека (синхронизация сравнивает
        его с /site-version.txt и собирает сайт заново, даже если вершина репозитория та же)."""
        rows = ["client %s" % (self.client_id or "")]
        rows += ["our %s %s" % (b, p) for p, b in sorted(self.ours.items())]
        rows += ["withdrawn %s" % p for p in sorted(self.withdrawn)]
        rows += ["approved %s %s %s" % (a or "new", b or "delete", p) for p, a, b in sorted(self.approved)]
        return hashlib.sha1("\n".join(rows).encode()).hexdigest()


@dataclass
class Decision:
    tree: dict[str, str]                  # перечень сборки: путь -> blob
    source: dict[str, str]                # путь -> head | deployed (откуда брать файл)
    held: list[tuple[str, str, str, str]]  # (путь, вид new|edit|delete, выложенный blob или "", blob вершины или "")


def decide(head: dict[str, str], deployed: dict[str, str], facts: Facts) -> Decision:
    tree: dict[str, str] = {}
    source: dict[str, str] = {}
    held: list[tuple[str, str, str, str]] = []
    for path in sorted(set(head) | set(deployed)):
        h, d = head.get(path), deployed.get(path)
        if h is not None and h == d:
            tree[path], source[path] = h, "head"
        elif h is not None:
            # человек одобрял удаление этой версии: она не возвращается ни как наша (Ж3), ни по прежнему одобрению
            # перехода (Ж8, Issue #993), пока возврат не одобрен позже удаления
            deleted_at = facts.approval_time((path, h, ""))
            back_at = facts.approval_time((path, d or "", h))
            ours = facts.ours.get(path) == h and deleted_at is None
            if ours or (back_at is not None and (deleted_at is None or back_at > deleted_at)):
                tree[path], source[path] = h, "head"
            else:
                held.append((path, NEW if d is None else EDIT, d or "", h))
                if d is not None:
                    tree[path], source[path] = d, "deployed"
        elif d is not None:
            # одобренное удаление действует, только если оно позже, чем эта версия вернулась по одобрению (зеркало Ж8,
            # приемка «сломай» PR 1006, Н1); равное время: держится
            deleted_at = facts.approval_time((path, d, ""))
            arrived_at = facts.arrival_time(path, d)
            if path in facts.withdrawn or (deleted_at is not None and (arrived_at is None or deleted_at > arrived_at)):
                continue
            held.append((path, DELETE, d, ""))
            tree[path], source[path] = d, "deployed"
    return Decision(tree, source, held)


def load_facts(db: Session, repository_id: int = REPO_ID) -> Facts:
    clients = set(db.scalars(select(RepoAccess.client_id).where(RepoAccess.repository_id == repository_id)))
    if not clients:
        return Facts()
    if len(clients) > 1:
        raise Ambiguous("repo_many_clients")
    client_id = clients.pop()
    facts = Facts(client_id=client_id)
    for p, a, b, at in db.execute(select(RepoBlobApproval.path, RepoBlobApproval.base_sha, RepoBlobApproval.blob_sha,
                                         RepoBlobApproval.decided_at)
                                  .where(RepoBlobApproval.client_id == client_id,
                                         RepoBlobApproval.repository_id == repository_id,
                                         RepoBlobApproval.state == "approved")):
        facts.approved.add((p, a, b))
        facts.approved_at[(p, a, b)] = at.timestamp() if at is not None else 0.0
    row = db.scalar(select(RepoAccess).where(RepoAccess.client_id == client_id,
                                             RepoAccess.repository_id == repository_id))
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    try:
        fmt = RepoFormat.parse(row.format, site.url) if row is not None and row.format and site else None
    except FormatError:
        fmt = None
    if fmt is None:
        return facts  # без формата путь статьи неизвестен: наших файлов нет, все новое держится
    q = (select(Article.slug, Article.withdrawn_at, Publication.repo_blob_sha, Publication.status)
         .join(Publication, (Publication.article_id == Article.id) & (Publication.client_id == Article.client_id))
         .where(Article.client_id == client_id, Publication.channel == "site"))
    for slug, withdrawn_at, blob, status in db.execute(q):
        path = fmt.path(slug)
        if not blog_path(path):
            continue
        if withdrawn_at is not None:
            facts.withdrawn.add(path)
        elif status in OUR_STATUSES and blob and BLOB_RE.match(blob):
            facts.ours[path] = blob
    # снятая статья не дает «наших» файлов по своему пути, даже если у нее несколько строк публикации
    for path in facts.withdrawn:
        facts.ours.pop(path, None)
    return facts


def record_held(db: Session, facts: Facts, held: list[tuple[str, str, str, str]],
                repository_id: int = REPO_ID) -> tuple[int, int]:
    """Удержанное в очередь «Ждет решения»: новая строка pending или отметка last_seen_at у известной. Отклоненное
    человеком не возвращается в pending. Одобренный переход, который все равно держится (человек позже одобрил удаление
    этой версии, а файл вернули, Issue #993, Ж8), снова становится pending: это новый вопрос человеку. Новых строк за
    круг не больше MAX_NEW_PENDING: остальное держится без строки до следующего круга (задание сообщает тревогу).
    Возвращает (новых строк, не записано из-за предела)."""
    if facts.client_id is None or not held:
        return 0, 0
    added = capped = 0
    t = now()
    known = {(p, a, b): st for p, a, b, st in db.execute(
        select(RepoBlobApproval.path, RepoBlobApproval.base_sha, RepoBlobApproval.blob_sha, RepoBlobApproval.state)
        .where(RepoBlobApproval.repository_id == repository_id))}
    for path, _kind, base, blob in held:
        state = known.get((path, base, blob))
        if state in (None, "approved") and added >= MAX_NEW_PENDING:
            capped += 1
            continue
        if state == "approved":
            db.execute(update(RepoBlobApproval)
                       .where(RepoBlobApproval.repository_id == repository_id, RepoBlobApproval.path == path,
                              RepoBlobApproval.base_sha == base, RepoBlobApproval.blob_sha == blob,
                              RepoBlobApproval.state == "approved")
                       .values(state="pending", decided_at=None, decided_by=None, first_seen_at=t, last_seen_at=t))
            added += 1
            continue
        # ON CONFLICT: сверка выката и синхронизация блога могут идти одновременно, вторая не падает на ключе
        stmt = (pg_insert(RepoBlobApproval)
                .values(id=uuid.uuid4(), client_id=facts.client_id, repository_id=repository_id, path=path,
                        base_sha=base, blob_sha=blob, state="pending", first_seen_at=t, last_seen_at=t)
                .on_conflict_do_update(constraint="uq_repo_blob_approval", set_={"last_seen_at": t})
                .returning(RepoBlobApproval.first_seen_at))
        if db.execute(stmt).scalar_one() == t:
            added += 1
    db.commit()
    return added, capped


# ---------- очередь «Ждет решения» (часть 5в, решение 150): файлы, которые держит выкладка ----------

MAX_ROWS = 200
OUTCOMES = {"approve": "approved", "reject": "rejected"}


class FileDecisionError(ValueError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code, self.status = code, status


def _kind(base: str, blob: str) -> str:
    return NEW if not base else (DELETE if not blob else EDIT)


def _history_url(repo: str | None, path: str) -> str | None:
    """Ссылка на историю файла в репозитории (закрытый: откроет только тот, у кого есть доступ). Имя репозитория из
    подключения клиента, путь только вида blog/<slug>.md, поэтому в адрес ничего лишнего не попадает."""
    if not repo or not gh_guard_repo_ok(repo) or not blog_path(path):
        return None
    return "https://github.com/%s/commits/main/%s" % (repo, path)


def gh_guard_repo_ok(repo: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}", repo or "")) and ".." not in repo


def pending_files(db: Session, limit: int = MAX_ROWS) -> list[dict]:
    """Удержанные файлы по всем клиентам, старые первыми. Текста файлов у нас нет: путь, вид, blob SHA и ссылка на
    историю файла в репозитории (человек читает текст там)."""
    from echo_api.models import Client

    q = (select(RepoBlobApproval, Client.name, Client.slug, RepoAccess.repo)
         .join(Client, Client.id == RepoBlobApproval.client_id)
         .outerjoin(RepoAccess, (RepoAccess.client_id == RepoBlobApproval.client_id)
                    & (RepoAccess.repository_id == RepoBlobApproval.repository_id))
         .where(RepoBlobApproval.state == "pending")
         .order_by(RepoBlobApproval.first_seen_at, RepoBlobApproval.path)
         .limit(limit))
    out = []
    for row, name, slug, repo in db.execute(q):
        out.append({"id": str(row.id), "client_id": str(row.client_id), "client_name": name or "",
                    "client_slug": slug or "", "repo": repo or "", "path": row.path,
                    "kind": _kind(row.base_sha, row.blob_sha), "base_sha": row.base_sha, "blob_sha": row.blob_sha,
                    "first_seen_at": row.first_seen_at.isoformat(), "last_seen_at": row.last_seen_at.isoformat(),
                    "history_url": _history_url(repo, row.path)})
    return out


def pending_count(db: Session) -> int:
    from sqlalchemy import func

    return db.scalar(select(func.count()).select_from(RepoBlobApproval)
                     .where(RepoBlobApproval.state == "pending")) or 0


def decide_file(db: Session, row_id, outcome: str, *, user_id, at, confirmed: bool = False) -> RepoBlobApproval:
    """Решение человека по удержанному файлу: approve (файл или удаление выходит со следующей сборкой блога) или reject
    (держится, в pending не возвращается). Одобрение только с подтверждением, что текст прочитан в репозитории: файл
    положил не наш публикатор. Без commit: его делает вызывающий вместе с журналом."""
    if outcome not in OUTCOMES:
        raise FileDecisionError("bad_outcome", 400)
    row = db.scalar(select(RepoBlobApproval).where(RepoBlobApproval.id == row_id).with_for_update())
    if row is None:
        raise FileDecisionError("not_found", 404)
    if row.state != "pending":
        raise FileDecisionError("not_waiting", 409)
    if outcome == "approve" and not confirmed:
        raise FileDecisionError("confirm_required", 409)
    row.state, row.decided_at, row.decided_by = OUTCOMES[outcome], at, user_id
    db.flush()
    return row


def _alert(added: int, capped: int) -> None:
    """Оповещение команде о новых удержанных файлах: только числа, без путей и текста (Telegram за рубежом)."""
    if not added and not capped:
        return
    try:
        from echo_api import alerts

        text = "Блог echo-ai.tech: %d новых файлов ждут решения (админка, «Ждет решения»)" % added
        if capped:
            text += "; еще %d не записаны из-за предела за круг" % capped
        alerts.send(text)
    except Exception:  # оповещение не должно ломать решение по файлам
        import logging

        logging.getLogger("echo_api.site_blog").warning("оповещение о файлах блога не отправлено", exc_info=True)


def _out(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def run(db: Session, cmd: str, text: str) -> int:
    if cmd == "decide":
        parsed = parse_lines(text, ("D", "H"))
        facts = load_facts(db)
        dec = decide(parsed["H"], parsed["D"], facts)
        added, capped = record_held(db, facts, dec.held)
        _alert(added, capped)
        _out({"schema": 1, "deployed": manifest_hash(parsed["D"]), "manifest": manifest_hash(dec.tree),
              "decisions": facts.digest(), "client": facts.client_id is not None, "new_pending": added,
              "pending_capped": capped,
              "tree": [[p, dec.tree[p], dec.source[p]] for p in sorted(dec.tree)],
              "held": [list(x) for x in dec.held]})
        return 0
    if cmd == "verify":
        parsed = parse_lines(text, ("D", "M"))
        facts = load_facts(db)
        dec = decide(parsed["M"], parsed["D"], facts)
        ok = not dec.held and dec.tree == parsed["M"]
        _out({"schema": 1, "ok": ok, "manifest": manifest_hash(parsed["M"]), "decisions": facts.digest(),
              "held": [list(x) for x in dec.held]})
        return 0 if ok else 4
    raise InputError("bad_command")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or argv[0] not in ("decide", "verify"):
        print("использование: python -m echo_api.site_blog decide|verify < строки", file=sys.stderr)
        return 2
    text = sys.stdin.read(4 * 1024 * 1024 + 1)
    if len(text) > 4 * 1024 * 1024:
        print("ввод больше 4 МиБ", file=sys.stderr)
        return 2
    from echo_api.database import session_factory

    try:
        with session_factory()() as db:
            return run(db, argv[0], text)
    except InputError as e:
        print("неверный ввод: %s" % e, file=sys.stderr)
        return 2
    except Ambiguous as e:
        print("решение невозможно: %s" % e, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
