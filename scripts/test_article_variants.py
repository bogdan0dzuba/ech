"""Проверки создания анонсов без сети."""
import tempfile
import unittest
from pathlib import Path

import article_variants as variants
import check_articles as checks


class VariantTests(unittest.TestCase):
    def test_channels(self):
        self.assertEqual(variants.selected_channels("channels: site, vk, tg"), ["tg", "vk"])
        self.assertEqual(variants.selected_channels("Бриф"), [])

    def test_checker_accepts_generated_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            month = Path(tmp) / "2026-12"
            month.mkdir()
            article = month / "01-ventilation.md"
            title = "Расчет воздухообмена склада по объему помещения"
            body = ("Для расчета воздухообмена склада сначала определите объем помещения. "
                    "Умножьте объем на кратность воздухообмена и сравните результат с требованиями к помещению. "
                    "В статье приведен шаблон таблицы для проверки расчета.")
            written = []
            files, warnings = variants.write_variants(article, ["tg", "vk"], title, body, written)
            self.assertEqual(warnings, [])
            art = checks.Doc(article, article.name, {"channels": "site, tg, vk"}, body, body)
            client = checks.Client("test", Path(tmp), articles=[art], brief="channels: site, tg, vk")
            cfg = checks.load_config(Path(__file__).resolve().parents[1] / "content/quality.toml")
            for path in files:
                text = path.read_text()
                code = path.stem.split(".")[-1]
                variant = checks.Doc(path, path.name, {"article": article.stem, "channel": code},
                                     text.split("---\n", 2)[2], text)
                findings = []
                checks.check_variant(variant, client, cfg, findings)
                self.assertEqual([f.code for f in findings], [])
                self.assertEqual(text.count("{{article_url}}"), 1)

    def test_short_text_refused(self):
        with self.assertRaises(ValueError):
            variants.render_variant("a", "tg", "Заголовок", "Коротко")


from test_generate_articles import Base, BRIEF, ANSWER, TODAY, ga


class GenerationVariants(Base):
    def setUp(self):
        super().setUp()
        (self.cdir / "brief-public.md").write_text(BRIEF + "\nchannels: site, tg, vk\n", encoding="utf-8")

    def assert_variants(self, result):
        self.assertEqual([f for f in result["findings"] if f["level"] == "error"], [])
        article = self.repo / result["articles"][0]["file"] if isinstance(result["articles"][0], dict) else None
        if article is None:
            article = self.repo / next(f for f in result["files"] if "/channels/" not in f)
        meta, _ = ga.ca.parse_front_matter(article.read_text())
        self.assertEqual(meta["channels"], "site, tg, vk")
        for code in ("tg", "vk"):
            self.assertTrue((article.parent / "channels" / f"{article.stem}.{code}.md").is_file())

    def test_run(self):
        from test_generate_articles import ok
        result, _, _ = self.run_gen([ok()])
        self.assert_variants(result)

    def test_ingest(self):
        import json
        task = ga.prepare(self.repo, self.cdir.name, 1, None, today=TODAY)
        task_path = self.repo / "task.json"
        task_path.write_text(json.dumps(task), encoding="utf-8")
        answers = self.repo / "answers"
        answers.mkdir()
        (answers / "kuhnya-na-zakaz-razmery.md").write_text(ANSWER, encoding="utf-8")
        result = ga.ingest(self.repo, task_path, answers, None, "Sonnet 5.5", "high",
                           "https://claude.ai/code/session_x", today=TODAY)
        self.assert_variants(result)

    def test_failed_channel_preserves_other_files(self):
        from unittest.mock import patch
        from test_generate_articles import ok
        original = variants.render_variant
        def render(stem, channel, title, body):
            if channel == "tg":
                raise ValueError("не готово")
            return original(stem, channel, title, body)
        with patch.object(variants, "render_variant", side_effect=render):
            result, _, _ = self.run_gen([ok()])
        self.assertIsNotNone(result["articles"][0]["cost"])
        self.assertTrue(any("tg" in note for note in result["notes"]))
        article = self.repo / result["articles"][0]["file"]
        meta, _ = ga.ca.parse_front_matter(article.read_text())
        self.assertEqual(meta["channels"], "site, vk")
        self.assertEqual([p.name for p in (article.parent / "channels").iterdir()], [f"{article.stem}.vk.md"])
