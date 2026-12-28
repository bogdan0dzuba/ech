#!/usr/bin/env python3
"""Похожа ли новая статья на статью другого клиента (Issue #1569, #98, п. 1; docs/CONTENT-QUALITY.md, раздел 4, п. 15).

Статьи всех клиентов пишет один движок. Если у двух сайтов одной ниши выйдут одинаковые тексты или один план с
замененными словами, поисковик вправе счесть это массовым контентом. `check_articles.py` сравнивает статьи только внутри
клиента, здесь каждая измененная статья сравнивается со статьями остальных клиентов.

Похоже, если выполнено одно из двух (пороги в content/quality.toml, раздел [other_clients]):
- other-client-text: общих кусков по пять слов не меньше доли `text` от меньшего текста;
- other-client-headings: совпало не меньше `headings_min` подзаголовков и не меньше доли `headings` от меньшего плана.
  Города и слова о цене в подзаголовках не различают их, как и в запросах.

С чем сравнивается: статьи других клиентов в основе PR и в проверяемом коммите и, если `--branch` это не main, статьи в
открытых ветках `gen/<другой клиент>/...`: очередь пишет нескольким клиентам сразу. Из двух похожих веток отвечает та,
чья статья записана позже, иначе обе ушли бы в отказ.

Тайна клиента: в выводе только своя статья и номера ее строк. Чей текст совпал и его адрес не печатаются.

Запуск из content-ci.yml закрытого репозитория (правила из ech по SHA из ech.sha):
  python -I ech/scripts/check_other_clients.py --repo . --config ech/content/quality.toml --base origin/main --branch "$HEAD_BRANCH"
Код выхода: 0 похожих нет, 1 есть, 2 сравнить не удалось.
Предел: пересказ другими словами под другими подзаголовками скрипт не видит.
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I не добавляет каталог скрипта
import check_articles as ca  # noqa: E402

DEFAULTS = {"text": 0.15, "headings": 0.5, "headings_min": 4, "heading_same": 0.6}
ARTICLE = re.compile(r"content/([^/\x00-\x1f]+)/\d{4}-\d{2}/[^/\x00-\x1f]+\.md")  # без управляющих: путь идет в журнал
GEN = "refs/remotes/origin/gen/"
HEADING = re.compile(r"#{2,6}\s+(.+)")


class Prints(NamedTuple):
    """Отпечаток статьи: куски текста и основы слов подзаголовков."""
    text: set
    headings: list


def git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    p = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"git {args[0]}: " + p.stderr.decode("utf-8", "replace").strip()[:200])
    return p.stdout


def listed(repo: Path, ref: str) -> dict:
    """{путь статьи: blob} в дереве ref."""
    out = {}
    for row in git(repo, "ls-tree", "-r", "-z", ref, "--", "content/").decode("utf-8", "surrogateescape").split("\0"):
        head, _, path = row.partition("\t")
        if ARTICLE.fullmatch(path) and head.split()[1] == "blob":
            out[path] = head.split()[2]
    return out


def read_blobs(repo: Path, shas: list) -> dict:
    """{blob: текст} одним запуском git: у всех клиентов тысячи статей."""
    raw = git(repo, "cat-file", "--batch", stdin="".join(s + "\n" for s in shas).encode())
    out, at = {}, 0
    for sha in shas:
        end = raw.index(b"\n", at)
        size = int(raw[at:end].split()[2])
        out[sha] = raw[end + 1:end + 1 + size].decode("utf-8", "replace")
        at = end + size + 2
    return out


def written_at(repo: Path, base: str, ref: str, path: str) -> int:
    """Когда статью последний раз записали в ветке ref после основы."""
    return int(git(repo, "log", "-1", "--format=%ct", f"{base}..{ref}", "--", path) or 0)


def prints(text: str, cfg: dict) -> Prints:
    try:
        body = ca.parse_front_matter(text)[1]
    except ValueError:  # такой файл отклонит check_articles; здесь сравниваем то, что есть
        body = text
    body = ca.body_without_sources(body)
    heads = [ca.query_stemset(m.group(1), cfg) for m in map(HEADING.fullmatch, body.splitlines()) if m]
    return Prints(ca.shingles(body, cfg["shingles"]["size"]), [h for h in heads if h])


def same_headings(mine: Prints, theirs: Prints, conf: dict) -> list:
    """Подзаголовки mine, у которых есть своя пара в theirs."""
    left, out = list(theirs.headings), []
    for h in mine.headings:
        twin = next((x for x in left if ca.jaccard(h, x) >= conf["heading_same"]), None)
        if twin is not None:
            left.remove(twin)
            out.append(h)
    return out


def compare(mine: Prints, theirs: Prints, conf: dict) -> dict:
    """{код: что совпало}; пусто, если статьи не похожи."""
    out = {}
    common = mine.text & theirs.text
    if common and len(common) >= conf["text"] * min(len(mine.text), len(theirs.text)):
        out["other-client-text"] = common
    heads = same_headings(mine, theirs, conf)
    if len(heads) >= conf["headings_min"] and len(heads) >= conf["headings"] * min(len(mine.headings), len(theirs.headings)):
        out["other-client-headings"] = heads
    return out


def lines_of(text: str, code: str, common, cfg: dict) -> list:
    """Номера строк своей статьи, на которых стоит совпавшее."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        m = HEADING.fullmatch(line)
        if (ca.query_stemset(m.group(1), cfg) in common if m else False) if code == "other-client-headings" \
                else ca.shingles(line, cfg["shingles"]["size"]) & common:
            out.append(n)
    if not out and code == "other-client-text":  # совпали короткие строки списка: кусок переходит со строки на строку
        rows = text.splitlines()
        out = [n for n, line in enumerate(rows, 1) if line.strip()
               and ca.shingles(" ".join(rows[n - 1:n + cfg["shingles"]["size"]]), cfg["shingles"]["size"]) & common]
    return out


def neighbours(repo: Path, base: str | None, branch: str) -> list:
    """[(путь, blob, время записи)] статей, с которыми сравниваем. Время None: статья уже принята."""
    out = {(path, sha): None for ref in filter(None, (base, "HEAD")) for path, sha in listed(repo, ref).items()}
    if base and branch and branch != "main":
        refs = git(repo, "for-each-ref", "--format=%(refname)", GEN).decode().split()
        for ref in refs:
            slug = ref.removeprefix(GEN).split("/")[0]
            for path, sha in listed(repo, ref).items():
                # чужие папки в ветке это копии main: смотреть время каждой из тысяч незачем
                if ARTICLE.fullmatch(path).group(1) != slug or (path, sha) in out:
                    continue
                if at := written_at(repo, base, ref, path):  # 0: ветка статью не писала, это прежний текст из main
                    out[path, sha] = (at, ref)
    return [(path, sha, at) for (path, sha), at in out.items()]


def check(repo: Path, cfg: dict, base: str | None, branch: str) -> list:
    """[(путь, код, номера строк)] измененных статей, похожих на статьи других клиентов."""
    conf = {**DEFAULTS, **cfg.get("other_clients", {})}
    head = listed(repo, "HEAD")
    changed = ca.changed_files(base, repo) if base else head
    mine = {path: sha for path, sha in head.items() if path in changed}
    if not mine:
        return []
    # статью, которую этот же PR убирает, не считаем: иначе перенос папки клиента под новым именем похож сам на себя
    others = [(path, sha, at) for path, sha, at in neighbours(repo, base, branch) if path in head or path not in changed]
    texts = read_blobs(repo, sorted({*mine.values(), *(sha for _, sha, _ in others)}))
    ready = {path: prints(texts[sha], cfg) for path, sha in mine.items()}
    found = {}
    for other, twin, at in others:
        theirs = prints(texts[twin], cfg)
        for path, sha in mine.items():
            if ARTICLE.fullmatch(other).group(1) == ARTICLE.fullmatch(path).group(1):
                continue
            alike = compare(ready[path], theirs, conf)
            if alike and at is not None and at > (written_at(repo, base, "HEAD", path), GEN + branch.removeprefix("gen/")):
                continue
            for code, common in alike.items():
                found.setdefault((path, code), set()).update(lines_of(texts[sha], code, common, cfg))
    return [(path, code, sorted(lines)) for (path, code), lines in sorted(found.items())]


def like_others(repo: Path, cfg: dict, ref: str, client: str, text: str) -> list:
    """[(код, номера строк text)]: похожа ли еще не записанная статья клиента на статьи других клиентов в дереве ref.
    Для исполнителя на сервере (author_cycle.py): он пишет прямо в main, мимо content-ci.yml."""
    conf = {**DEFAULTS, **cfg.get("other_clients", {})}
    shas = sorted({sha for path, sha in listed(repo, ref).items() if ARTICLE.fullmatch(path).group(1) != client})
    mine, found = prints(text, cfg), {}
    for theirs in read_blobs(repo, shas).values():
        for code, common in compare(mine, prints(theirs, cfg), conf).items():
            found.setdefault(code, set()).update(lines_of(text, code, common, cfg))
    return [(code, sorted(lines)) for code, lines in sorted(found.items())]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=".", help="корень закрытого репозитория (полная история, все ветки)")
    ap.add_argument("--config", required=True, help="пороги (content/quality.toml)")
    ap.add_argument("--base", default="", help="git-ссылка основы; пусто: проверить все статьи")
    ap.add_argument("--branch", default="", help="имя проверяемой ветки; main или пусто: открытые ветки не читать")
    args = ap.parse_args(argv)
    if not Path(args.config).is_file():  # молча взять умолчания вместо закрепленных порогов нельзя
        print("::error::нет файла порогов: сравнение с другими клиентами не выполнено")
        return 2
    try:
        found = check(Path(args.repo).resolve(), ca.load_config(Path(args.config)), args.base or None, args.branch)
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"::error::сравнение с другими клиентами не выполнено ({type(e).__name__})")
        return 2
    rows = [f"[{code}] {path} строки {', '.join(map(str, lines))}" for path, code, lines in found]
    for row in rows:
        print("::error::" + row)
    print(f"Похожих на статьи других клиентов: {len({path for path, _, _ in found})}")
    if rows:
        print("Нужны другой пример, другой порядок и свои подзаголовки по брифу этого клиента, а не замена слов.")
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("# Похоже на статью другого клиента\n" + "".join(f"- {r}\n" for r in rows))
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
