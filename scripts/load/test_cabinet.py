"""Проверки ограничений запуска и расчета метрик без базы."""
import os
import unittest
from unittest.mock import patch

from cabinet import ME, SCREENS, clear_libpq_environment, spread, summarize, validate_url, wrong_client


class CabinetTests(unittest.TestCase):
    def test_local_tcp_only(self):
        url = validate_url("postgresql+psycopg://agent@127.0.0.1:5432/echo_load_test")
        self.assertEqual(url.database, "echo_load_test")
        for raw in (
            "postgresql+psycopg://agent@remote:5432/echo_load_test",
            "postgresql+psycopg://agent@/echo_load_test",
            "postgresql+psycopg://agent@127.0.0.1/echo_load_test",
            "postgresql+psycopg://agent@127.0.0.1:5432/production",
            "postgresql+psycopg://agent@127.0.0.1:5432/echo_load_test?host=remote",
            "postgresql://agent@127.0.0.1:5432/echo_load_test",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_url(raw)

    def test_libpq_environment_cannot_override_host(self):
        with patch.dict(os.environ, {"PGHOSTADDR": "192.0.2.1", "PGSERVICE": "other",
                                     "PGOPTIONS": "-c search_path=other", "HTTPS_PROXY": "http://127.0.0.1:1"}):
            clear_libpq_environment()
            self.assertFalse(any(key.startswith("PG") for key in os.environ))
            self.assertNotIn("HTTPS_PROXY", os.environ)

    def test_metrics_include_errors_and_percentiles(self):
        paths = SCREENS["Статьи"]
        rows = [(path, float(i), None) for path in paths for i in range(1, 21)]
        rows.append((paths[0], 21.0, "HTTP 500"))
        result = summarize(rows, 2)
        self.assertEqual((result["requests"], result["errors"], result["error_types"]), (61, 1, ["HTTP 500"]))
        self.assertEqual(result["requests_per_second"], 30.5)
        self.assertEqual(result["paths"][paths[0]], {"count": 21, "p50_ms": 11, "p95_ms": 20, "max_ms": 21})
        self.assertEqual(spread([]), {})

    def test_foreign_data_is_an_error(self):
        user = ("token", 7, "Клиент 7")
        self.assertIsNone(wrong_client(ME, {"client": {"id": 7}}, user))
        self.assertTrue(wrong_client(ME, {"client": {"id": 8}}, user))
        self.assertIsNone(wrong_client("/api/articles", [{"title": "Клиент 7: статья"}], user))
        self.assertTrue(wrong_client("/api/articles", [{"title": "Клиент 8: статья"}], user))
        self.assertTrue(wrong_client("/api/articles", [], user))
        self.assertTrue(wrong_client("/api/brief", {"name": "Клиент 8"}, user))


if __name__ == "__main__":
    unittest.main()
