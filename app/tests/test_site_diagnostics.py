"""Проверки подсказок без сетевых запросов."""

import datetime as dt
import unittest

from echo_api import site_diagnostics as diagnostics


def sample():
    return {
        "status": "ok",
        "final_url": "https://example.com/",
        "engine": {"value": "wordpress"},
        "metrika": {"status": "found", "ids": ["123456"], "tag_managers": ["Google Tag Manager"]},
        "ga4": {"status": "not_found_in_html"},
        "verification": {"google": True, "yandex": False},
        "blog": {"status": "found"},
        "https": {"final_https": True},
        "noindex": {"status": "ok", "noindex": False},
        "robots": {"status": "ok", "blocks_all": False},
        "sitemap": {"status": "ok", "exists": False},
    }


class SiteDiagnosticsTests(unittest.TestCase):
    def test_existing_resources_are_checked_before_creation(self):
        result = diagnostics.diagnose(sample(), "example.com")
        self.assertEqual(result["metrika"]["action"], "connect_existing")
        self.assertEqual(result["ga4"]["action"], "check_existing")
        self.assertEqual(result["tag_manager"]["state"], "detected_access_required")
        self.assertEqual(result["verification"]["action"], "check_ownership")
        self.assertEqual(result["sitemap"]["action"], "prepare_sitemap")

    def test_missing_evidence_is_not_absence(self):
        raw = sample()
        raw.update(
            metrika={"status": "not_determined"},
            ga4={},
            verification=None,
            robots={"status": "no_data"},
            sitemap={},
            blog={},
        )
        result = diagnostics.diagnose(raw, "example.com")
        for key in ("metrika", "ga4", "verification", "indexing", "sitemap", "blog"):
            self.assertEqual(result[key]["state"], "unknown", key)

    def test_foreign_redirect_and_failure_do_not_offer_installation(self):
        for raw in (dict(sample(), final_url="https://other.example/"), dict(sample(), status="unavailable")):
            result = diagnostics.diagnose(raw, "example.com")
            self.assertTrue(all(item["action"] == "retry_probe" for item in result.values()))

    def test_indexing_requires_review(self):
        raw = sample()
        raw["robots"]["blocks_all"] = True
        self.assertEqual(diagnostics.diagnose(raw, "example.com")["indexing"]["action"], "review_indexing")

    def test_freshness_uses_original_time(self):
        now = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)
        self.assertEqual(diagnostics.freshness("2026-12-19T00:00:00Z", now), "stale")
        self.assertEqual(diagnostics.freshness("2026-12-19T00:00:01Z", now), "fresh")
        self.assertEqual(diagnostics.freshness("2026-12-21T00:00:00Z", now), "unknown")
        self.assertEqual(diagnostics.with_freshness({})["next_action"], "retry_probe")
        legacy = diagnostics.with_freshness(
            {"checked_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        )
        self.assertFalse(legacy["diagnostics_current"])

    def test_www_is_same_site(self):
        result = diagnostics.diagnose(dict(sample(), final_url="https://www.example.com/"), "example.com")
        self.assertEqual(result["metrika"]["action"], "connect_existing")


if __name__ == "__main__":
    unittest.main()
