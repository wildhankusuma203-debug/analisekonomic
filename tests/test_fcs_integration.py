"""
Unit tests for FCS API v3 USD Calendar Integration, Deduplication, Merge,
NFP/CPI Matching Priority, Quota-Safe Caching/Cooldown, and Vercel CDN Bypass Headers.
"""

import asyncio
import importlib
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone


def _load_api_index_module():
    """Import api.index cleanly even in offline VMs where httpx/dotenv aren't globally installed."""
    if "dotenv" not in sys.modules:
        dotenv_stub = types.ModuleType("dotenv")
        dotenv_stub.load_dotenv = lambda *args, **kwargs: None  # type: ignore
        sys.modules["dotenv"] = dotenv_stub

    if "httpx" not in sys.modules:
        httpx_stub = types.ModuleType("httpx")

        class _HTTPStatusError(Exception):
            def __init__(self, msg="", response=None):
                super().__init__(msg)
                self.response = response

        class _TimeoutException(Exception):
            pass

        class _RequestError(Exception):
            pass

        class _Dummy:
            def __init__(self, *args, **kwargs):
                pass

        httpx_stub.HTTPStatusError = _HTTPStatusError  # type: ignore
        httpx_stub.TimeoutException = _TimeoutException  # type: ignore
        httpx_stub.RequestError = _RequestError  # type: ignore
        httpx_stub.AsyncClient = _Dummy  # type: ignore
        httpx_stub.Timeout = _Dummy  # type: ignore
        httpx_stub.Limits = _Dummy  # type: ignore
        sys.modules["httpx"] = httpx_stub

    return importlib.import_module("api.index")


class _MockResponse:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _MockAsyncClient:
    def __init__(self, fcs_payload, fe_payload=None):
        self.fcs_payload = fcs_payload
        self.fe_payload = fe_payload if fe_payload is not None else []
        self.fcs_calls = []
        self.fe_calls = []

    async def get(self, url, params=None, headers=None, timeout=None):
        if "fcsapi.com" in url:
            self.fcs_calls.append({"url": url, "params": dict(params or {})})
            return _MockResponse(self.fcs_payload)
        self.fe_calls.append({"url": url})
        return _MockResponse(self.fe_payload)


class TestFcsApiV3Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_api_index_module()

    def setUp(self) -> None:
        self.mod._FCS_CACHE = None
        self.mod._CALENDAR_CACHE = None
        self.mod._LAST_FCS_FORCE_REFRESH = 0.0
        self.mod._LAST_FORCE_REFRESH.clear()

    def test_1_fcs_deduplication_and_formatting(self) -> None:
        raw_fcs = [
            # Duplicate pair: empty actual first, then actual populated
            {
                "title": "ADP Employment Change",
                "currency": "USD",
                "date": "2026-12-02 13:15:00",
                "actual": "",
                "forecast": "150",
                "previous": "184",
                "scale": "K",
                "importance": "2",
            },
            {
                "title": "ADP Employment Change",
                "currency": "USD",
                "date": "2026-12-02 13:15:00",
                "actual": "146",
                "forecast": "",
                "previous": "",
                "scale": "K",
                "importance": "2",
            },
            # Duplicate pair: actual first, then empty actual second (must keep actual!)
            {
                "title": "ISM Services Employment",
                "currency": "USD",
                "date": "2026-12-04 15:00:00",
                "actual": "51.5",
                "forecast": "51.0",
                "previous": "50.8",
                "unit": "",
                "scale": "",
                "importance": "1",
            },
            {
                "title": "ISM Services Employment",
                "currency": "USD",
                "date": "2026-12-04 15:00:00",
                "actual": "",
                "forecast": "51.0",
                "previous": "50.8",
                "unit": "",
                "scale": "",
                "importance": "1",
            },
            # Percentage formatting
            {
                "title": "Average Hourly Earnings MoM",
                "currency": "USD",
                "date": "2026-12-04 13:30:00",
                "actual": "0.4",
                "forecast": "0.3",
                "previous": "0.3",
                "unit": "%",
                "importance": "2",
            },
            # Raw thousands without scale
            {
                "title": "Initial Jobless Claims",
                "currency": "USD",
                "date": "2026-12-03 13:30:00",
                "actual": "224000",
                "forecast": "215000",
                "previous": "215000",
                "unit": "",
                "scale": "",
                "importance": "2",
            },
            # Non-USD must be ignored
            {
                "title": "German CPI YoY",
                "currency": "EUR",
                "date": "2026-12-04 10:00:00",
                "actual": "2.2",
                "unit": "%",
            },
        ]

        deduped = self.mod._deduplicate_fcs_events(raw_fcs)
        self.assertEqual(len(deduped), 4)
        by_title = {e["title"]: e for e in deduped}

        self.assertEqual(by_title["ADP Employment Change"]["actual"], "146K")
        self.assertEqual(by_title["ADP Employment Change"]["forecast"], "150K")
        self.assertEqual(by_title["ADP Employment Change"]["previous"], "184K")
        self.assertEqual(self.mod.parse_calendar_number("146K"), 146000.0)

        self.assertEqual(by_title["ISM Services Employment"]["actual"], "51.5")
        self.assertEqual(by_title["Average Hourly Earnings MoM"]["actual"], "0.4%")
        self.assertEqual(by_title["Initial Jobless Claims"]["actual"], "224K")

    def test_2_fcs_cache_60m_and_15m_force_refresh_cooldown(self) -> None:
        self.assertEqual(self.mod.FCS_CACHE_TTL_SECONDS, 3600.0)
        self.assertEqual(self.mod.FCS_REFRESH_COOLDOWN_SECONDS, 900.0)

        sample_fcs = {
            "status": True,
            "code": 200,
            "response": [
                {
                    "title": "Non Farm Payrolls",
                    "currency": "USD",
                    "date": "2026-12-04 13:30:00",
                    "actual": "227",
                    "forecast": "200",
                    "previous": "36",
                    "scale": "K",
                    "importance": "2",
                }
            ],
        }
        client = _MockAsyncClient(sample_fcs)

        # Unconfigured key -> 0 HTTP calls
        unconf = asyncio.run(self.mod.fetch_fcs_usd_actuals(client, "", refresh=False))
        self.assertEqual(unconf["status"], "unconfigured")
        self.assertEqual(len(client.fcs_calls), 0)

        # First live fetch uses v3 endpoint & (today-6d .. today+2d)
        r1 = asyncio.run(self.mod.fetch_fcs_usd_actuals(client, "TEST_SECRET_KEY", refresh=False))
        self.assertEqual(r1["status"], "ok")
        self.assertEqual(len(client.fcs_calls), 1)
        call = client.fcs_calls[0]
        self.assertEqual(call["url"], "https://fcsapi.com/api-v3/forex/economy_cal")
        self.assertEqual(call["params"]["symbol"], "USD")
        today = datetime.now(timezone.utc).date()
        self.assertEqual(call["params"]["from"], (today - timedelta(days=6)).strftime("%Y-%m-%d"))
        self.assertEqual(call["params"]["to"], (today + timedelta(days=2)).strftime("%Y-%m-%d"))

        # Normal poll (refresh=False) uses 60-minute cache -> no extra credit spent
        r2 = asyncio.run(self.mod.fetch_fcs_usd_actuals(client, "TEST_SECRET_KEY", refresh=False))
        self.assertEqual(r2["status"], "cached")
        self.assertEqual(len(client.fcs_calls), 1)

        # First force-refresh allowed (elapsed >= 15m since _LAST_FCS_FORCE_REFRESH == 0)
        r3 = asyncio.run(self.mod.fetch_fcs_usd_actuals(client, "TEST_SECRET_KEY", refresh=True))
        self.assertEqual(r3["status"], "ok")
        self.assertEqual(len(client.fcs_calls), 2)

        # Immediate second force-refresh blocked by 15-minute cooldown -> returns cached!
        r4 = asyncio.run(self.mod.fetch_fcs_usd_actuals(client, "TEST_SECRET_KEY", refresh=True))
        self.assertEqual(r4["status"], "cached")
        self.assertEqual(len(client.fcs_calls), 2)

    def test_3_merge_into_faireconomy_and_ism_priority_matching(self) -> None:
        fe_payload = [
            {
                "title": "ISM Manufacturing PMI",
                "country": "USD",
                "date": "2026-12-01T15:00:00+00:00",
                "impact": "High",
                "forecast": "47.5",
                "previous": "46.5",
                "actual": "",
            },
            {
                "title": "ISM Services PMI",
                "country": "USD",
                "date": "2026-12-03T15:00:00+00:00",
                "impact": "High",
                "forecast": "55.5",
                "previous": "56.0",
                "actual": "",
            },
            {
                "title": "ADP Non-Farm Employment Change",
                "country": "USD",
                "date": "2026-12-03T13:15:00+00:00",
                "impact": "High",
                "forecast": "150K",
                "previous": "184K",
                "actual": "",
            },
        ]

        fcs_payload = {
            "status": True,
            "response": [
                # Matches FairEconomy ADP row (injects actual)
                {
                    "title": "ADP Employment Change",
                    "currency": "USD",
                    "date": "2026-12-03 13:15:00",
                    "actual": "146",
                    "forecast": "150",
                    "previous": "184",
                    "scale": "K",
                    "importance": "2",
                },
                # Matches FairEconomy ISM Services PMI
                {
                    "title": "ISM Services PMI",
                    "currency": "USD",
                    "date": "2026-12-03 15:00:00",
                    "actual": "52.1",
                    "forecast": "55.5",
                    "previous": "56.0",
                    "importance": "2",
                },
                # Extra FCS sub-indices missing from FairEconomy!
                {
                    "title": "ISM Services Employment",
                    "currency": "USD",
                    "date": "2026-12-03 15:00:00",
                    "actual": "51.5",
                    "forecast": "51.0",
                    "previous": "50.8",
                    "importance": "1",
                },
                {
                    "title": "ISM Services Prices",
                    "currency": "USD",
                    "date": "2026-12-03 15:00:00",
                    "actual": "58.2",
                    "forecast": "58.0",
                    "previous": "58.1",
                    "importance": "1",
                },
                {
                    "title": "ISM Manufacturing Employment",
                    "currency": "USD",
                    "date": "2026-12-01 15:00:00",
                    "actual": "48.1",
                    "forecast": "45.0",
                    "previous": "44.4",
                    "importance": "1",
                },
                {
                    "title": "ISM Manufacturing Prices",
                    "currency": "USD",
                    "date": "2026-12-01 15:00:00",
                    "actual": "50.3",
                    "forecast": "55.2",
                    "previous": "54.8",
                    "importance": "1",
                },
            ],
        }

        old_key = os.environ.get("FCS_API_KEY")
        os.environ["FCS_API_KEY"] = "UNIT_TEST_KEY"
        try:
            client = _MockAsyncClient(fcs_payload, fe_payload)
            cal = asyncio.run(self.mod.fetch_faireconomy_usd(client, refresh=False))
        finally:
            if old_key is None:
                os.environ.pop("FCS_API_KEY", None)
            else:
                os.environ["FCS_API_KEY"] = old_key

        self.assertEqual(cal["status"], "ok")
        self.assertEqual(cal["fcs_status"], "ok")
        events = cal["events"]

        # Verify ADP actual injected & delta computed accurately (-4K -> dovish!)
        adp = self.mod._match_calendar_event(events, ["adp non-farm", "adp nonfarm", "adp employment"])
        self.assertIsNotNone(adp)
        self.assertEqual(adp["actual"], "146K")
        self.assertEqual(adp["effect_tone"], "dovish")

        # Verify ISM Services Employment beats ISM Services PMI even though PMI appeared earlier in FE!
        ism_srv_emp = self.mod._match_calendar_event(events, ["ism services employment", "ism services pmi", "ism services"])
        self.assertIsNotNone(ism_srv_emp)
        self.assertEqual(ism_srv_emp["title"], "ISM Services Employment")
        self.assertEqual(ism_srv_emp["actual"], "51.5")

        # Verify ISM Manufacturing Employment beats ISM Manufacturing PMI!
        ism_mfg_emp = self.mod._match_calendar_event(events, ["ism manufacturing employment", "ism manufacturing pmi", "ism manufacturing"])
        self.assertIsNotNone(ism_mfg_emp)
        self.assertEqual(ism_mfg_emp["title"], "ISM Manufacturing Employment")
        self.assertEqual(ism_mfg_emp["actual"], "48.1")

        # Verify ISM Prices sub-indices added and matched cleanly for CPI predictor
        ism_mfg_prices = self.mod._match_calendar_event(events, ["ism manufacturing prices paid", "ism manufacturing prices"])
        self.assertIsNotNone(ism_mfg_prices)
        self.assertEqual(ism_mfg_prices["actual"], "50.3")

        ism_srv_prices = self.mod._match_calendar_event(events, ["ism services prices paid", "ism services prices"])
        self.assertIsNotNone(ism_srv_prices)
        self.assertEqual(ism_srv_prices["actual"], "58.2")

    def test_4_cache_bypass_headers(self) -> None:
        h_ref = self.mod._build_cache_headers(True)
        self.assertEqual(h_ref["Cache-Control"], "no-store, no-cache, must-revalidate")
        self.assertEqual(h_ref["CDN-Cache-Control"], "no-store")
        self.assertEqual(h_ref["Vercel-CDN-Cache-Control"], "no-store")

        h_norm = self.mod._build_cache_headers(False)
        self.assertIn("s-maxage=60", h_norm["Cache-Control"])
        self.assertNotIn("CDN-Cache-Control", h_norm)


if __name__ == "__main__":
    unittest.main()
