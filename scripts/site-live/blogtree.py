#!/usr/bin/env python3
"""Дерево статей блога echo-ai.tech для сборки site-live (решение 895, часть 5б; docs/SITE-REPO-ISOLATION.md, раздел 3).

Только пути `blog/<slug>.md` и git blob SHA (sha1 от «blob <размер>\\0<байты>»), без разбора текста статей.
Команды:
  ls-tree GITDIR COMMIT          строки «blob путь» вершины (git ls-tree -r -z, только обычные файлы)
  extract TAR DIR                распаковать выложенный блог (только обычные файлы blog/<slug>.md); печатает строки «blob путь»
  listing DIR                    строки «blob путь» файлов DIR/blog/*.md (имена не нашего вида: отказ)
  assemble DECISION GITDIR DEPLOYED OUT  дерево сборки по решению сервера (JSON из echo-ctl site-blog-decide): файл вершины
                                 из git, удержанный из выложенного блога; каждый blob сверяется; печатает sha1 перечня
  manifest DIR LIST              перечень «blob путь» дерева DIR в файл LIST, печатает его sha1
Код 0 успех, 1 отказ (причина в stderr без текста статей), 2 аргументы.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile

PATH_RE = re.compile(r"^blog/[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_FILES = 5000
MAX_FILE = 1024 * 1024  # 1 МиБ на статью: больше статьи не бывают, огромный файл это не статья


class Refused(Exception):
    pass


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def article_path(p: str) -> bool:
    return len(p) <= 150 and bool(PATH_RE.match(p))


def manifest_text(files: dict) -> str:
    return "".join("%s %s\n" % (files[p], p) for p in sorted(files))


def git(gitdir, *args) -> bytes:
    return subprocess.run(["git", "--git-dir", gitdir, *args], check=True, capture_output=True).stdout


def ls_tree(gitdir, commit):
    if not SHA_RE.match(commit):
        raise Refused("commit")
    out = []
    for rec in git(gitdir, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
        if not rec:
            continue
        meta, _, path = rec.partition(b"\t")
        mode, typ, sha = meta.decode().split(" ")
        p = path.decode("utf-8", "replace")
        # обычные файлы; ссылки, подмодули и пути с управляющими символами (их не примет echo-ctl) не передаются
        if typ != "blob" or mode not in ("100644", "100755") or any(ord(c) < 32 for c in p) or "\ufffd" in p:
            continue
        out.append("%s %s" % (sha, p))
    return out


def _deployed(deployed_dir, path):
    if not deployed_dir or deployed_dir == "-":
        return None
    full = os.path.join(deployed_dir, path)
    if os.path.islink(full) or not os.path.isfile(full):
        return None
    with open(full, "rb") as f:
        return f.read(MAX_FILE + 1)


def _put(out_dir, path, data):
    dest = os.path.join(out_dir, path)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)


def extract(tar_path, out_dir):
    files = {}
    with tarfile.open(tar_path, "r:") as tf:
        for m in tf.getmembers():
            name = m.name[2:] if m.name.startswith("./") else m.name
            if m.isdir() and name in ("blog", "blog/", "", "."):
                continue
            if not m.isfile() or not article_path(name) or m.size > MAX_FILE or name in files:
                raise Refused("tar_member")
            data = tf.extractfile(m).read()
            files[name] = blob_sha(data)
            _put(out_dir, name, data)
    if len(files) > MAX_FILES:
        raise Refused("too_many_files")
    return ["%s %s" % (files[p], p) for p in sorted(files)]


def listing(d):
    files = {}
    base = os.path.join(d, "blog")
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            full = os.path.join(base, name)
            p = "blog/" + name
            if os.path.islink(full) or not os.path.isfile(full) or not article_path(p):
                raise Refused("tree_entry")
            with open(full, "rb") as f:
                data = f.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise Refused("file_too_big")
            files[p] = blob_sha(data)
    for entry in os.listdir(d):
        if entry != "blog":
            raise Refused("tree_entry")
    if len(files) > MAX_FILES:
        raise Refused("too_many_files")
    return files


def assemble(decision_path, gitdir, deployed_dir, out_dir):
    with open(decision_path) as f:
        dec = json.load(f)
    if dec.get("schema") != 1 or not isinstance(dec.get("tree"), list) or not SHA_RE.match(dec.get("manifest", "")):
        raise Refused("decision")
    files = {}
    os.makedirs(os.path.join(out_dir, "blog"), exist_ok=True)
    for item in dec["tree"]:
        if not (isinstance(item, list) and len(item) == 3):
            raise Refused("decision")
        path, sha, src = item
        if not article_path(path) or not SHA_RE.match(sha) or path in files:
            raise Refused("decision")
        if src not in ("head", "deployed"):
            raise Refused("decision")
        # Файл без изменений сервер помечает "head"; без репозитория
        # (режим deployed) берем его из выложенной копии: blob все равно
        # сверяется ниже.
        if src == "head" and gitdir is not None:
            data = git(gitdir, "cat-file", "blob", sha)
        else:
            data = _deployed(deployed_dir, path)
            if data is None:
                raise Refused("no_repo" if src == "head" else "deployed_missing")
        if len(data) > MAX_FILE or blob_sha(data) != sha:
            raise Refused("blob_mismatch")
        _put(out_dir, path, data)
        files[path] = sha
    h = hashlib.sha1(manifest_text(files).encode()).hexdigest()
    if h != dec["manifest"]:
        raise Refused("manifest_mismatch")
    return h


def main(argv):
    try:
        if len(argv) == 3 and argv[0] == "ls-tree":
            sys.stdout.write("".join(x + "\n" for x in ls_tree(argv[1], argv[2])))
        elif len(argv) == 3 and argv[0] == "extract":
            sys.stdout.write("".join(x + "\n" for x in extract(argv[1], argv[2])))
        elif len(argv) == 2 and argv[0] == "listing":
            files = listing(argv[1])
            sys.stdout.write(manifest_text(files))
        elif len(argv) == 5 and argv[0] == "assemble":
            print(assemble(argv[1], argv[2] if argv[2] != "-" else None, argv[3], argv[4]))
        elif len(argv) == 3 and argv[0] == "manifest":
            text = manifest_text(listing(argv[1]))
            with open(argv[2], "w") as f:
                f.write(text)
            print(hashlib.sha1(text.encode()).hexdigest())
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Refused as e:
        print("отказ: %s" % e, file=sys.stderr)
        return 1
    except (subprocess.CalledProcessError, tarfile.TarError, OSError, ValueError) as e:
        print("отказ: %s" % type(e).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
