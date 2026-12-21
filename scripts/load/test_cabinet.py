"""Проверки ограничений запуска и расчета метрик без базы."""
import os
import unittest
from unittest.mock import patch

from cabinet import PATHS, clear_libpq_environment, summarize, validate_url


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
                                     "PGOPTIONS": "-c search_path=other"}):
            clear_libpq_environment()
            self.assertFalse(any(key.startswith("PG") for key in os.environ))

    def test_metrics_include_errors_and_percentiles(self):
        rows = [(path, float(i), None) for path in PATHS for i in range(1, 21)]
        rows.append((PATHS[0], 21.0, "HTTP 500"))
        result = summarize(rows, 2)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["requests_per_second"], 40.5)
        self.assertEqual(result["paths"][PATHS[0]]["p95_ms"], 20.0)


if __name__ == "__main__":
    unittest.main()
