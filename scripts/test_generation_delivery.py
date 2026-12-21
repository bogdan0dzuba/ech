"""Проверка выдачи генерации без сети и GitHub Actions."""
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = [ROOT / ".github/workflows/content-generate.yml",
             ROOT / "scripts/content-repo/content-generate.yml"]


def blocks(path):
    text = path.read_text(encoding="utf-8")
    return [textwrap.dedent(part.split("\n          PY", 1)[0])
            for part in text.split("          python3 -I - <<'PY'\n")[1:]]


class Delivery(unittest.TestCase):
    def test_delivery(self):
        for workflow in WORKFLOWS:
            stage, push = blocks(workflow)
            for mode, script in [("stage", stage), ("push", push)]:
                for case in ["valid", "only", "foreign", "traversal", "missing", "symlink", "exists"]:
                    with self.subTest(workflow=workflow.name, mode=mode, case=case), tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                        art = "content/client/2026-12/01-test.md"
                        var = "content/client/2026-12/channels/01-test.tg.md"
                        files = [art, var]
                        if case == "only":
                            files = [var]
                        elif case == "foreign":
                            files.append("content/other/2026-12/01-test.md")
                        elif case == "traversal":
                            files.append("../escape.md")
                        elif case == "missing":
                            files = [var]
                        source = root if mode == "stage" else root / "gen-out/files"
                        for name in [art, var]:
                            p = source / name
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text("---\narticle: 01-test\nchannel: tg\n---\nТекст\n" if name == var else "Статья", encoding="utf-8")
                        if case == "symlink":
                            folder = source / "content/client/2026-12/channels"
                            folder.rename(folder.with_name("real"))
                            folder.symlink_to("real", target_is_directory=True)
                        if case == "exists":
                            if mode == "stage":
                                p = root / "gen-out/files" / art
                            else:
                                p = root / art
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text("старый")
                        (root / "gen-out").mkdir(exist_ok=True)
                        (root / "gen-out/files.txt").write_text("\n".join(files) + "\n")
                        result = subprocess.run(["python3", "-I", "-c", script], cwd=root,
                                                env={**os.environ, "CLIENT": "client"}, capture_output=True)
                        self.assertEqual(result.returncode == 0, case == "valid", result.stderr.decode())
                        if case == "valid":
                            dest = root / "gen-out/files" if mode == "stage" else root
                            self.assertTrue((dest / art).is_file())
                            self.assertTrue((dest / var).is_file())
