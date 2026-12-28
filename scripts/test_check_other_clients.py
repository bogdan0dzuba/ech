"""Сравнение статей разных клиентов (check_other_clients.py) на настоящем git."""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import check_articles as ca
import check_other_clients as oc

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "content" / "quality.toml"
TEMPLATE = ROOT / "scripts" / "content-repo" / "content-ci.yml"


def words(prefix: str, n: int) -> str:
    """n разных слов: общих кусков у текстов с разными приставками нет."""
    letters = "абвгдежзик"
    return " ".join(prefix + "".join(letters[int(d)] for d in f"{i:03d}") for i in range(n))


def article(*sections, title="Заголовок") -> str:
    """sections: (подзаголовок, абзац)."""
    return f"---\ntitle: {title}\n---\n" + "\n".join(f"## {h}\n\n{p}\n" for h, p in sections)


PLAN = ["Какой объем септика нужен семье", "Как выбрать место на участке", "Что проверить перед монтажом",
        "Сколько стоит установка в Казани", "Когда нужна откачка"]


class OtherClients(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origin, self.repo = Path(tmp.name) / "origin", Path(tmp.name) / "repo"
        self.origin.mkdir()
        self.clock = 1_800_000_000
        self.git("init", "-q", "-b", "main")
        self.put("beta", "01-vzyal.md", article(*[(h, words("бета" + "абвгд"[i], 60)) for i, h in enumerate(PLAN)]))
        self.commit("база")

    def git(self, *args, cwd=None):
        self.clock += 60
        env = {**os.environ, "GIT_AUTHOR_DATE": f"{self.clock} +0000", "GIT_COMMITTER_DATE": f"{self.clock} +0000"}
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd or self.origin,
                              env=env, check=True, capture_output=True, text=True).stdout

    def put(self, client, name, text):
        p = self.origin / "content" / client / "2027-01" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def branch(self, client, text, name="01-novaya.md", start="main"):
        self.git("checkout", "-q", "-b", f"gen/{client}/2027-01-01-1", start)
        self.put(client, name, text)
        self.commit("статья")

    def run_check(self, branch, base="origin/main"):
        """Как content-ci: полный клон со всеми ветками, рабочее дерево на проверяемой ветке."""
        subprocess.run(["rm", "-rf", str(self.repo)], check=True)
        self.git("clone", "-q", "-b", branch, str(self.origin), str(self.repo))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            code = oc.main(["--repo", str(self.repo), "--config", str(CONFIG), "--base", base, "--branch", branch])
        return code, out.getvalue()

    def test_different_article_passes(self):
        self.branch("alfa", article(*[(f"Свой раздел {w}", words(w, 60)) for w in ("один", "другой", "третий", "пятый")]))
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1"), (0, "Похожих на статьи других клиентов: 0\n"))

    def test_copied_text_is_blocked_with_own_lines_only(self):
        self.branch("alfa", article(("Свой раздел", words("свое", 60)), ("Второй", words("бетаб", 60))))
        code, out = self.run_check("gen/alfa/2027-01-01-1")
        self.assertEqual(code, 1)
        self.assertIn("::error::[other-client-text] content/alfa/2027-01/01-novaya.md строки 10\n", out)
        self.assertNotIn("headings", out)
        self.assertNotIn("beta", out)           # чей текст, не говорим
        self.assertNotIn("01-vzyal", out)
        self.assertNotIn("бетаб", out)          # и сам текст тоже

    def test_like_others_skips_own_articles(self):
        """Для исполнителя на сервере: статья еще не записана; свои статьи клиента чужими не считаются."""
        text = article(*[(h, words("бета" + "абвгд"[i], 60)) for i, h in enumerate(PLAN)])
        cfg = oc.ca.load_config(CONFIG)
        self.assertEqual(oc.like_others(self.origin, cfg, "HEAD", "beta", text), [])
        self.assertEqual([code for code, lines in oc.like_others(self.origin, cfg, "HEAD", "alfa", text) if lines],
                         ["other-client-headings", "other-client-text"])

    def test_text_threshold(self):
        """Порог от меньшего текста: 56 кусков у нашей статьи из 100 слов общего абзаца и своих слов."""
        conf = {**oc.DEFAULTS, "text": 0.5}
        self.assertEqual(set(oc.compare(oc.Prints(set("абвг"), []), oc.Prints(set("абдежз"), []), conf)), {"other-client-text"})
        self.assertEqual(oc.compare(oc.Prints(set("абвгд"), []), oc.Prints(set("абежзи"), []), conf), {})
        self.assertEqual(oc.compare(oc.Prints(set(), []), oc.Prints(set(), []), conf), {})
        # короткая статья целиком внутри длинной, в обе стороны
        short, long = oc.Prints(set("аб"), []), oc.Prints(set("абвгдежзик"), [])
        self.assertTrue(oc.compare(short, long, conf) and oc.compare(long, short, conf))

    def test_same_plan_with_another_city_is_blocked(self):
        """Текст свой, а план чужой: город, цена, порядок слов и окончания не различают подзаголовки."""
        plan = ["Какой объем септика нужен для семьи", "Как на участке выбрать место", "Что проверить до монтажа",
                "Стоимость установки в Самаре", "Мой раздел"]
        self.branch("alfa", article(*[(h, words("альф" + "абвгд"[i], 60)) for i, h in enumerate(plan)]))
        code, out = self.run_check("gen/alfa/2027-01-01-1")
        self.assertEqual(code, 1)
        self.assertIn("[other-client-headings] content/alfa/2027-01/01-novaya.md строки 4, 8, 12, 16\n", out)
        self.assertNotIn("other-client-text", out)

    def test_headings_need_both_number_and_share(self):
        def plan(n, own=0):
            return oc.Prints(set(), [frozenset({str(i)}) for i in range(n)] + [frozenset({f"свой {i}"}) for i in range(own)])
        conf = oc.DEFAULTS
        self.assertIn("other-client-headings", oc.compare(plan(4, 4), plan(4, 5), conf))
        self.assertEqual(oc.compare(plan(3), plan(3), conf), {})             # три совпавших мало
        self.assertTrue(oc.compare(plan(4), plan(4, 9), conf) and oc.compare(plan(4, 9), plan(4), conf))  # план внутри плана
        self.assertEqual(oc.compare(plan(4, 5), oc.Prints(set(), plan(4).headings + [frozenset({c}) for c in "абвгд"]), conf), {})

    def test_one_heading_is_matched_once(self):
        """Четыре одинаковых подзаголовка против одного это одна пара."""
        one = frozenset({"монтаж"})
        self.assertEqual(oc.same_headings(oc.Prints(set(), [one] * 4), oc.Prints(set(), [one]), oc.DEFAULTS), [one])

    def test_own_articles_and_sources_are_not_compared(self):
        self.put("alfa", "01-staraya.md", article(("Свой", words("альфа", 80))))
        self.commit("статья alfa")
        text = article(("Свой", words("альфа", 80)), ("Источники", words("бетаа", 60)))
        self.branch("alfa", text, "02-novaya.md")
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 0)

    def test_main_newer_than_branch_is_seen(self):
        """Ветка начата до того, как похожая статья вошла в main: рабочее дерево ее не видит, основа видит."""
        text = article(("Раздел", words("общий", 80)))
        self.branch("alfa", text)
        self.git("checkout", "-q", "main")
        self.put("gamma", "01-pozzhe.md", text)
        self.commit("статья gamma")
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 1)

    def test_only_later_of_two_open_branches_is_blocked(self):
        text = article(("Раздел", words("общий", 80)))
        self.branch("gamma", text)
        self.branch("alfa", text)
        self.assertEqual(self.run_check("gen/gamma/2027-01-01-1")[0], 0)
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 1)
        # пустой коммит в раннюю ветку (или удаление соседней статьи) время самой статьи не меняет
        self.git("checkout", "-q", "gen/gamma/2027-01-01-1")
        self.git("commit", "-q", "--allow-empty", "-m", "позже")
        self.assertEqual(self.run_check("gen/gamma/2027-01-01-1")[0], 0)
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 1)

    def test_same_second_blocks_exactly_one(self):
        text = article(("Раздел", words("общий", 80)))
        self.branch("gamma", text)
        self.clock -= 180  # checkout, add, commit: та же секунда записи
        self.branch("alfa", text)
        times = {self.git("log", "-1", "--format=%ct", f"gen/{c}/2027-01-01-1") for c in ("alfa", "gamma")}
        self.assertEqual(len(times), 1)
        self.assertEqual({self.run_check(f"gen/{c}/2027-01-01-1")[0] for c in ("alfa", "gamma")}, {0, 1})

    def test_merged_article_with_leftover_branch_is_not_later(self):
        """Статья соседа слита в main, его ветка осталась: статья уже принята, копия не проходит, хотя записана раньше."""
        text = article(("Раздел", words("общий", 80)))
        self.branch("alfa", text)
        self.branch("gamma", text)
        self.git("checkout", "-q", "main")
        self.put("gamma", "01-novaya.md", text)
        self.commit("слияние одним коммитом")
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 1)

    def test_old_text_in_untouched_branch_does_not_count(self):
        """Сосед переписал статью в main, а его ветка о другой статье начата раньше и хранит прежний текст."""
        self.branch("beta", article(("Другое", words("гамма", 80))), "02-drugaya.md")
        self.git("checkout", "-q", "main")
        self.put("beta", "01-vzyal.md", article(("Новое", words("дельта", 80))))
        self.commit("переписали")
        self.branch("alfa", article(("Второй", words("бетаб", 60))))
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 0)

    def test_match_across_short_lines_still_names_lines(self):
        bits = words("бетаб", 60).split()
        text = article(("Свой", "\n".join("- " + " ".join(bits[i:i + 3]) for i in range(0, 60, 3))))
        self.branch("alfa", text)
        code, out = self.run_check("gen/alfa/2027-01-01-1")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"строки \d+(, \d+)+\n")

    def test_rejected_and_stale_branches_do_not_count(self):
        text = article(("Раздел", words("общий", 80)))
        self.git("checkout", "-q", "-b", "rejected/gen/gamma/x")
        self.put("gamma", "01-otkaz.md", text)
        self.commit("отказ")
        # старая ветка третьего клиента хранит прежнее дерево чужой папки: считается только ее собственная
        self.git("checkout", "-q", "main")
        self.put("beta", "02-snyali.md", text)
        self.commit("вышла")
        self.branch("gamma", article(("Другое", words("гамма", 80))))
        self.git("checkout", "-q", "main")
        self.git("rm", "-q", "content/beta/2027-01/02-snyali.md")
        self.commit("сняли")
        self.branch("alfa", text)
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 0)

    def test_untouched_similar_pair_does_not_block_others(self):
        text = article(("Раздел", words("общий", 80)))
        self.put("gamma", "01-a.md", text)
        self.put("delta", "01-b.md", text)
        self.commit("давняя пара")
        self.branch("alfa", article(("Другое", words("альфа", 80))))
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 0)
        self.git("checkout", "-q", "main")
        code, out = self.run_check("main", base="")  # полная проверка называет обе
        self.assertEqual((code, out.count("::error::")), (1, 2))

    def test_two_clients_in_one_change_are_compared(self):
        text = article(("Раздел", words("общий", 80)))
        self.git("checkout", "-q", "-b", "gen/alfa/2027-01-01-1")
        self.put("alfa", "01-a.md", text)
        self.put("gamma", "01-b.md", text)
        self.commit("две сразу")
        code, out = self.run_check("gen/alfa/2027-01-01-1")
        self.assertEqual((code, out.count("::error::")), (1, 2))

    def test_renamed_client_folder_is_not_another_client(self):
        """docs/ADMIN.md, 4б: git mv content/<старое> content/<новое>. Чужая копия в том же PR все равно видна."""
        self.git("checkout", "-q", "-b", "pereimenovanie")
        self.git("mv", "content/beta", "content/beta-novaya")
        self.commit("новое имя")
        self.assertEqual(self.run_check("pereimenovanie")[0], 0)
        self.put("alfa", "01-kopiya.md", article(("Второй", words("бетаб", 60))))
        self.commit("копия")
        self.assertEqual(self.run_check("pereimenovanie")[0], 1)

    def test_push_to_main_reports_pair(self):
        self.put("alfa", "01-novaya.md", article(("Второй", words("бетаб", 60))))
        self.commit("слияние")
        self.assertEqual(self.run_check("main", base="origin/main~1")[0], 1)

    def test_broken_front_matter_is_still_compared(self):
        self.branch("alfa", "без карточки\n\n" + words("бетаб", 60) + "\n")
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 1)

    def test_link_instead_of_file_does_not_break_the_check(self):
        """В чужой ветке под именем статьи лежит ссылка на репозиторий: проверка остальных работает."""
        self.git("checkout", "-q", "-b", "gen/gamma/2027-01-01-1")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},content/gamma/2027-01/01-x.md")
        self.git("commit", "-q", "-m", "ссылка")
        self.branch("alfa", article(("Свой", words("альфа", 80))))
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1")[0], 0)

    def test_failure_is_not_silence(self):
        self.branch("alfa", article(("Свой", words("альфа", 80))))
        self.assertEqual(self.run_check("gen/alfa/2027-01-01-1", base="origin/net")[0], 2)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(oc.main(["--repo", str(self.repo), "--config", "/нет.toml"]), 2)

    def test_summary_is_written(self):
        self.branch("alfa", article(("Второй", words("бетаб", 60))))
        self.run_check("gen/alfa/2027-01-01-1")
        summary = self.repo.parent / "summary.md"
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            oc.main(["--repo", str(self.repo), "--config", str(CONFIG), "--base", "origin/main"])
        self.assertIn("[other-client-text] content/alfa/", summary.read_text(encoding="utf-8"))
        self.assertNotIn("beta", summary.read_text(encoding="utf-8"))


class Wiring(unittest.TestCase):
    def test_thresholds_come_from_config(self):
        self.assertEqual(ca.load_config(CONFIG)["other_clients"], oc.DEFAULTS)

    def test_step_runs_isolated_with_real_flags(self):
        """Запуск тем же способом, что в шаблоне: -I не находит соседний модуль без помощи скрипта."""
        code = "\n".join(l for l in TEMPLATE.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
        step = code.split('      - name: "Не похожа ли статья')[1]
        self.assertIn("if: ${{ !cancelled() && steps.base.outcome == 'success' }}", step)
        self.assertNotIn("${{", step.split("run: |")[1])  # значения события только через env
        flags = re.findall(r"--[a-z]+", step.split("check_other_clients.py")[-1])
        self.assertEqual(flags, ["--repo", "--config", "--base", "--branch"])
        done = subprocess.run([sys.executable, "-I", str(Path(oc.__file__)), "--help"], capture_output=True, text=True, cwd="/")
        self.assertEqual(done.returncode, 0, done.stderr)
        for flag in flags:
            self.assertIn(flag, done.stdout)


if __name__ == "__main__":
    unittest.main()
