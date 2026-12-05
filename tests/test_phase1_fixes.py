"""Regression tests for the Phase 1 critical fixes (see docs/PROJECT_AUDIT.md finding IDs).

These tests run offline: network calls are patched out.
"""
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import api
from api import _summarize_dealer_rates, app
from gold_scraper import GoldScraper, clean_url, validate_and_clean_products
from price_calculator import (
    BenchmarkUnavailableError,
    GoldPriceCalculator,
    benchmark_rate_for_purity,
    benchmark_status,
    expected_price_with_gst,
    normalize_purity,
)

R24 = 13200.0
R22 = 12100.0
ADMIN = {"X-Admin-Token": "test-admin-token"}


def _product(**kw):
    base = {
        "source": "Test", "title": "Test coin", "purity": "24K", "weight_grams": 1.0,
        "selling_price": 14000.0, "url": "https://www.example-retailer.com/p/1",
    }
    base.update(kw)
    return base


class TestPricingFixes(unittest.TestCase):
    def test_995_is_not_priced_as_9_karat(self):  # DATA-3
        self.assertEqual(normalize_purity("995"), "995")
        self.assertEqual(normalize_purity("999"), "24K")
        self.assertEqual(normalize_purity("916"), "22K")
        self.assertEqual(normalize_purity("9K"), "9K")
        self.assertIsNone(normalize_purity("gold"))
        rate = benchmark_rate_for_purity("995", R24, R22)
        self.assertAlmostEqual(rate, R24 * 0.995 / 0.999, places=1)

        p = {"weight_grams": 10, "selling_price": 136000, "purity": "995"}
        api._recalc_product_metrics(p, R24, R22)
        self.assertGreater(p["discount_percent"], -10)  # was -166% before the fix
        self.assertAlmostEqual(p["premium_percent"], -p["discount_percent"])

    def test_expected_price_includes_gst(self):  # DATA-6
        self.assertAlmostEqual(expected_price_with_gst(10, "24K", R24, R22), R24 * 10 * 1.03, places=2)
        self.assertAlmostEqual(expected_price_with_gst(8, "22K", R24, R22), R22 * 8 * 1.03, places=2)

    def test_benchmark_status_marks_old_data_stale(self):  # DATA-5/9
        fresh = {"fetched_at": datetime.now(timezone.utc).isoformat(), "gold": {"per_gram": {"999_landed": R24}}}
        old = {"fetched_at": (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()}
        naive_utc = {"timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat()}
        self.assertFalse(benchmark_status(fresh)["stale"])
        self.assertTrue(benchmark_status(old)["stale"])
        self.assertFalse(benchmark_status(naive_utc)["stale"])  # naive legacy timestamps are UTC
        self.assertFalse(benchmark_status(None)["available"])


class TestBenchmarkFallback(unittest.TestCase):
    def setUp(self):
        self.calc = GoldPriceCalculator()
        self.saved = (self.calc.CACHE_FILE, getattr(self.calc, "_memory_cache", None),
                      getattr(self.calc, "_memory_cache_time", 0))
        self.tmp = Path(tempfile.mkdtemp()) / "bullion_cache.json"
        self.calc.CACHE_FILE = self.tmp
        self.calc._memory_cache = None
        self.calc._memory_cache_time = 0

    def tearDown(self):
        self.calc.CACHE_FILE, self.calc._memory_cache, self.calc._memory_cache_time = self.saved

    def test_no_sources_and_no_cache_raises_instead_of_inventing(self):  # DATA-5
        with mock.patch.object(self.calc, "_fetch_from_dealers", return_value=None), \
                mock.patch.object(self.calc, "_fetch_from_api", return_value=None):
            with self.assertRaises(BenchmarkUnavailableError):
                self.calc.get_live_gold_price(force_refresh=True)

    def test_failure_serves_last_known_marked_stale_with_original_time(self):  # DATA-5
        fetched = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()
        self.tmp.write_text(json.dumps({
            "fetched_at": fetched, "timestamp": fetched, "source": "dealer_lowest_rate",
            "spot_price_per_gram": R24, "gold": {"per_gram": {"999_landed": R24, "22k_landed": R22}},
        }))
        with mock.patch.object(self.calc, "_fetch_from_dealers", return_value=None), \
                mock.patch.object(self.calc, "_fetch_from_api", return_value=None):
            data = self.calc.get_live_gold_price(force_refresh=True)
        self.assertTrue(data["stale"])
        self.assertEqual(data["fetched_at"], fetched)
        self.assertTrue(benchmark_status(data)["stale"])


class TestDealerRates(unittest.TestCase):
    def test_failed_fetches_never_produce_rates(self):  # DATA-4
        boom = mock.Mock(side_effect=ConnectionError("offline"))
        with mock.patch("requests.get", boom), mock.patch("requests.post", boom), \
                mock.patch("curl_cffi.requests.Session", side_effect=ConnectionError("offline")):
            rates = api._fetch_dealer_rates_sync()
        self.assertNotIn("_summary", rates)
        for key, entry in rates.items():
            self.assertFalse(entry["ok"], key)
            self.assertIsNone(entry["rate_24k_per_g"], key)

    def test_summary_uses_live_pre_gst_rates_and_drops_outliers(self):
        def live(r24, r22, gst=False):
            d = api._dealer_stub("X", "t", "https://x", includes_gst=gst)
            api._set_dealer_rates(d, r24, r22)
            return d

        dealers = {
            "a": live(13200, 12100),
            "b": live(13205, 12100),
            "mmtc": live(13596, 12463, gst=True),  # GST-inclusive quote → 13200 pre-GST
            "bad": live(9000, 8200),                # parsing glitch far below the others
            "down": api._dealer_stub("Down", "t", "https://y"),
        }
        summary = _summarize_dealer_rates(dealers)
        self.assertEqual(summary["sources_ok"], 3)
        self.assertIn("bad", summary["excluded_outliers"])
        self.assertAlmostEqual(dealers["mmtc"]["rate_24k_ex_gst"], 13200.0, places=0)
        self.assertGreaterEqual(summary["lowest_rate_24k"], 13199)


class TestValidationGate(unittest.TestCase):
    def test_500g_coin_parse_error_is_quarantined(self):  # DATA-1
        title = "C KRISHNIAH CHETTY JEWELLERS PVT LTD 24KT Gold Goddess Lakshmi Coin - 500 g"
        purity, weight = GoldScraper().extract_purity_and_weight(title)
        valid, rejected = validate_and_clean_products(
            [_product(title=title, purity=purity, weight_grams=weight, selling_price=8430)], R24, R22)
        self.assertEqual(valid, [])
        self.assertTrue(rejected[0]["reject_reason"].startswith("implausible_price_ratio"))

    def test_weight_limit_and_url_cleanup_and_dedupe(self):  # DATA-2
        rows = [
            _product(weight_grams=4304.31, selling_price=54987500),
            _product(url="https://www.bhimagold.com/products/haaram\r\n-ngo-1?utm_source=x", selling_price=14100),
            _product(url="https://www.bhimagold.com/products/haaram-ngo-1", selling_price=13900),
        ]
        valid, rejected = validate_and_clean_products(rows, R24, R22)
        self.assertEqual([r["reject_reason"] for r in rejected], ["weight_out_of_range"])
        self.assertEqual(len(valid), 1)  # duplicates collapse to the cheapest
        self.assertEqual(valid[0]["selling_price"], 13900)
        self.assertEqual(valid[0]["url"], "https://www.bhimagold.com/products/haaram-ngo-1")
        self.assertEqual(clean_url(" https://A.com/x/\n"), "https://a.com/x")

    def test_fair_listing_passes_with_premium(self):
        valid, _ = validate_and_clean_products([_product(selling_price=14000)], R24, R22)
        self.assertEqual(len(valid), 1)
        self.assertAlmostEqual(valid[0]["premium_percent"], round((14000 / (R24 * 1.03) - 1) * 100, 2), places=1)


class TestAccessControl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_scan_requires_admin_and_get_alias_removed(self):  # SEC-5
        self.assertEqual(self.client.post("/api/v1/scan", json={}).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/scan").status_code, 405)
        self.assertEqual(self.client.get("/api/v1/scan/status").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/scan/cancel").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/cache/clear").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/cache/clear", headers={"X-Admin-Token": "wrong"}).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/cache/clear", headers=ADMIN).status_code, 200)

    def test_mock_payments_disabled(self):  # SEC-1/2/6
        r = self.client.post("/api/v1/subscription/upgrade", json={"user_id": "x", "plan_id": "pro_monthly"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.client.post("/api/v1/subscription/webhook", json={"event": "x"}).status_code, 404)
        self.assertEqual(self.client.post("/api/v1/user/cards", json={"user_id": "x", "card_ids": []}).status_code, 404)

    def test_ssrf_and_whatsapp_relay_closed(self):  # SEC-3/4
        body = {"sku_id": "x", "title": "x", "platform": "x", "url": "http://127.0.0.1:5432", "weight_grams": 1}
        self.assertEqual(self.client.post("/api/v1/sniper/watch", json=body).status_code, 404)
        self.assertEqual(self.client.post("/api/v1/alerts/test-whatsapp", json={"phone": "1"}).status_code, 404)

    def test_public_config_reports_flags(self):
        data = self.client.get("/api/v1/config").json()
        self.assertFalse(data["features"]["subscriptions"])
        self.assertFalse(data["features"]["experimental_tools"])
        self.assertEqual(data["pricing"]["gst_percent"], 3.0)

    def test_cors_is_not_wildcard(self):  # SEC-4 (CORS)
        r = self.client.get("/api/v1/health", headers={"Origin": "https://evil.example"})
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "*")


class TestScanStatusAfterError(unittest.TestCase):
    def test_status_works_after_scan_error(self):  # REL-1
        manager = api.ScanProgressManager()
        with mock.patch.object(api, "_current_benchmark", return_value={"ok": True}), \
                mock.patch.object(api.scraper, "scrape_all", side_effect=RuntimeError("boom")):
            manager.start_scan(sites=["ajio"])
            manager._runner_thread.join(timeout=10)
        state = manager.to_dict()  # raised TypeError (naive vs aware datetime) before the fix
        self.assertEqual(state["status"], "error")
        self.assertIn("boom", state["error_message"])

    def test_scan_aborts_without_benchmark(self):  # DATA-5
        manager = api.ScanProgressManager()
        with mock.patch.object(api, "_current_benchmark", return_value=None), \
                mock.patch.object(api.scraper, "scrape_all") as scrape:
            manager.start_scan(sites=["ajio"])
            manager._runner_thread.join(timeout=10)
        scrape.assert_not_called()
        self.assertEqual(manager.to_dict()["status"], "error")


if __name__ == "__main__":
    unittest.main()
