from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import date as date_type, datetime
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import dashboard_server as dashboard  # noqa: E402


OLD_MTIME = 111
NEW_MTIME = 222
NOW_ISO = "2026-08-31T12:00:00+08:00"


def _portfolio(portfolio_id: str = "portfolio-old") -> dict:
    return {
        "portfolio_id": portfolio_id,
        "as_of": "2026-08-31",
        "accounts": [],
    }


def _quotes() -> dict:
    return {
        "ok": True,
        "generated_at": NOW_ISO,
        "positions": [
            {
                "thscode": "000001.SZ",
                "price": 10.0,
                "quote_time": NOW_ISO,
                "is_stale": False,
                "data_source": "腾讯财经",
                "official_validation": {
                    "required": True,
                    "state": "matched",
                    "passed": True,
                },
            }
        ],
        "watchlist": [],
        "portfolio": {
            "position_count": 1,
            "quote_coverage_count": 1,
            "config_mtime_ns": OLD_MTIME,
        },
        "market_status": {
            "state": "closed",
            "feed_stale": False,
            "quote_time": NOW_ISO,
        },
        "quote_validation": {
            "status": "healthy",
            "required_for_execution": True,
            "decision_verified": True,
            "positions": {"required_count": 1, "passed_count": 1, "verified": True},
            "watchlist": {"required_count": 0, "passed_count": 0, "verified": True},
        },
        "cache": {"expired": False},
    }


def _news() -> dict:
    return {
        "portfolio_id": "portfolio-old",
        "portfolio_config_mtime_ns": OLD_MTIME,
        "generated_at": NOW_ISO,
        "last_success_at": NOW_ISO,
        "stale": False,
        "refreshing": False,
        "items": [{"id": "news-1"}],
        "source_status": {},
    }


def _market_news(*, status: str = "healthy", item_id: str = "flash-1") -> dict:
    degraded = status != "healthy"
    source_status = {
        "cls": {"ok": True, "count": 1, "error": ""},
        "eastmoney": {
            "ok": not degraded,
            "count": 0 if degraded else 1,
            "error": "timeout" if degraded else "",
        },
    }
    items = [
        {
            "id": item_id,
            "title": f"市场快讯 {item_id}",
            "summary": "仅供测试",
            "published_at": NOW_ISO,
            "source_id": "cls",
            "source": "财联社",
            "url": "https://www.cls.cn/detail/1",
        }
    ]
    return {
        "schema_version": "market-news.v1",
        "ok": True,
        "degraded": degraded,
        "status": status,
        "generated_at": NOW_ISO,
        "last_attempt_at": NOW_ISO,
        "last_success_at": NOW_ISO,
        "latest_event_at": NOW_ISO,
        "content_fingerprint": dashboard._market_news_content_fingerprint(items),
        "source_status": source_status,
        "source_count": 1 if degraded else 2,
        "item_count": len(items),
        "items": items,
        "cache_age_seconds": 0,
        "ttl_seconds": dashboard.MARKET_NEWS_TTL_SECONDS,
        "stale": False,
        "refreshing": False,
        "errors": ["eastmoney: timeout"] if degraded else [],
    }


def _risk(account_snapshot: dict) -> dict:
    return {
        "ok": True,
        "state": "NORMAL",
        "data_quality": {
            "status": "GOOD",
            "account_snapshot": account_snapshot,
        },
        "cache": {"input_fingerprint": "risk-fingerprint"},
    }


def _fake_read_json(path: Path) -> dict:
    if path == dashboard.MARKET_SNAPSHOT_PATH:
        return {"data_date": "2026-08-28", "sources": {}}
    if path == dashboard.MACRO_SNAPSHOT_PATH:
        return {"pmi": {"period": "2026-08"}, "sources": {}}
    return {}


def _fake_market_state(*args, **kwargs) -> dict:
    return {
        "regime": "RISK_ON",
        "snapshot_id": "market-snapshot",
        "quality": {"status": "GOOD"},
    }


def _fake_opportunities(*args, **kwargs) -> dict:
    return {"ok": True, "radar_id": "radar-1", "items": []}


def _fake_events(*args, **kwargs) -> dict:
    return {"risk_state": "green", "input_errors": [], "alerts": []}


def _fake_liquidity(binding_sha256: str = "a" * 64) -> dict:
    return {
        "schema_version": 1,
        "payload_type": "portfolio-liquidity-adv.v1",
        "ok": True,
        "status": "fresh",
        "stale": False,
        "generated_at": NOW_ISO,
        "portfolio_id": "portfolio-old",
        "portfolio_as_of": "2026-08-31",
        "data_as_of": "2026-08-31",
        "policy_version": "test-policy",
        "input_errors": [],
        "input_binding": {"binding_sha256": binding_sha256},
        "coverage": {"complete": True},
        "positions": [{"thscode": "000001.SZ", "adv_cny": 1_000_000}],
        "evidence": {"evidence_sha256": "b" * 64},
    }


def _fake_rebalance(*args, **kwargs) -> dict:
    return {
        "status": "READY",
        "executable": False,
        "liquidity_gate": {"verified": True, "reasons": []},
    }


class DashboardResponseRedactionTests(unittest.TestCase):
    def test_json_boundary_recursively_redacts_credentials_without_mutating_input(self) -> None:
        secret = "sk-exampleSecretValue123456"
        payload = {
            "ok": False,
            "decision_ready": True,
            "data_quality": {"status": "GOOD", "errors": []},
            "errors": [
                f"Authorization: Bearer {secret}",
                f"api key: {secret}",
                "token=SYNTHETIC_ACCESS_TOKEN_123456789",
                "password=synthetic-password-value",
                f"https://example.test/data?access_token={secret}&page=1",
            ],
            f"source-{secret}": {"detail": "x" * 800},
            f"backup-{secret}": {"detail": "y" * 800},
            "news": {
                "title": "The secret: AI chips drive growth",
                "url": "https://news.example/SK-hynix-announces-new-HBM-memory",
            },
        }
        original = copy.deepcopy(payload)
        handler = object.__new__(dashboard.DashboardHandler)
        handler.wfile = io.BytesIO()
        handler.send_response = lambda _status: None
        handler.send_header = lambda _name, _value: None
        handler._security_headers = lambda: None
        handler.end_headers = lambda: None

        dashboard.DashboardHandler._send_json(handler, payload)

        encoded = handler.wfile.getvalue().decode("utf-8")
        decoded = json.loads(encoded)
        self.assertNotIn(secret, encoded)
        self.assertNotIn("SYNTHETIC_ACCESS_TOKEN_123456789", encoded)
        self.assertNotIn("synthetic-password-value", encoded)
        self.assertIn("[REDACTED]", encoded)
        redacted_keys = [key for key in decoded if key.startswith("[REDACTED_KEY_")]
        self.assertEqual(2, len(redacted_keys))
        self.assertEqual(
            {"x" * 800, "y" * 800},
            {decoded[key]["detail"] for key in redacted_keys},
        )
        self.assertEqual("The secret: AI chips drive growth", decoded["news"]["title"])
        self.assertEqual(
            "https://news.example/SK-hynix-announces-new-HBM-memory",
            decoded["news"]["url"],
        )
        self.assertTrue(decoded["response_redaction"]["applied"])
        self.assertFalse(decoded["decision_ready"])
        self.assertEqual("CRITICAL", decoded["data_quality"]["status"])
        self.assertIn(
            "HTTP_RESPONSE_CREDENTIAL_REDACTED",
            decoded["data_quality"]["errors"],
        )
        self.assertEqual(original, payload)


class DashboardDisconnectedClientTests(unittest.TestCase):
    def _handler(self):
        handler = object.__new__(dashboard.DashboardHandler)
        handler.send_response = lambda _status: None
        handler.send_header = lambda _name, _value: None
        handler._security_headers = lambda: None
        return handler

    def test_json_response_ignores_disconnect_while_flushing_headers(self) -> None:
        handler = self._handler()
        handler.end_headers = lambda: (_ for _ in ()).throw(BrokenPipeError())
        handler.wfile = io.BytesIO()

        dashboard.DashboardHandler._send_json(handler, {"ok": True})

    def test_json_response_ignores_connection_reset_while_writing_body(self) -> None:
        class ResettingStream:
            def write(self, _body: bytes) -> None:
                raise ConnectionResetError()

        handler = self._handler()
        handler.end_headers = lambda: None
        handler.wfile = ResettingStream()

        dashboard.DashboardHandler._send_json(handler, {"ok": True})


class DashboardDecisionCacheBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        with dashboard.DECISION_LOCK:
            self.saved_state = copy.deepcopy(dashboard.DECISION_STATE)

    def tearDown(self) -> None:
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.clear()
            dashboard.DECISION_STATE.update(self.saved_state)

    def test_same_identity_quantity_change_cannot_reuse_cached_decision(self) -> None:
        old = _portfolio()
        old["accounts"] = [
            {
                "account_id": "cash",
                "cash": 1_000,
                "debt": 0,
                "positions": [{"thscode": "000001.SZ", "quantity": 100}],
            }
        ]
        changed = copy.deepcopy(old)
        changed["accounts"][0]["positions"][0]["quantity"] = 999_999
        cached = {
            "schema_version": "decision-context.v1",
            "ok": True,
            "decision_ready": True,
            "snapshot_id": "old-decision-must-not-escape",
            "portfolio_binding": {
                "portfolio_id": old["portfolio_id"],
                "portfolio_as_of": old["as_of"],
                "config_mtime_ns": OLD_MTIME,
                "fingerprint_sha256": dashboard.portfolio_fingerprint_sha256(old),
            },
        }
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=cached,
                monotonic=dashboard.time.monotonic(),
                last_error="",
            )

        with (
            patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(changed, [], OLD_MTIME, ""),
            ),
            patch.object(
                dashboard,
                "_build_decision_context",
                side_effect=RuntimeError("synthetic rebuild failure"),
            ),
        ):
            result = dashboard.get_decision_context(force=False)

        self.assertFalse(result["ok"])
        self.assertFalse(result["decision_ready"])
        self.assertNotEqual("old-decision-must-not-escape", result.get("snapshot_id"))

    def test_failed_refresh_sanitizes_cached_actionable_plan(self) -> None:
        portfolio = _portfolio()
        cached = {
            "schema_version": "decision-context.v1",
            "ok": True,
            "decision_ready": True,
            "snapshot_id": "cached-ready",
            "portfolio_binding": {
                "portfolio_id": portfolio["portfolio_id"],
                "portfolio_as_of": portfolio["as_of"],
                "config_mtime_ns": OLD_MTIME,
                "fingerprint_sha256": dashboard.portfolio_fingerprint_sha256(portfolio),
            },
            "risk": {
                "ok": True,
                "data_quality": {
                    "account_snapshot": {
                        "current_verified": True,
                        "verified": True,
                        "stale": False,
                    }
                },
                "metrics": {"risk_reduction_required_cny": 10000},
                "actions": [],
            },
            "rebalance": {
                "status": "READY",
                "executable": True,
                "gate": {"verified": True, "reasons": []},
                "priority_draft": [],
                "execution": {"orders": [{"quantity": 100}]},
            },
        }
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=copy.deepcopy(cached),
                monotonic=dashboard.time.monotonic(),
                generation=1,
                last_error="",
            )
        with (
            patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(portfolio, [], OLD_MTIME, ""),
            ),
            patch.object(
                dashboard,
                "_build_decision_context",
                side_effect=RuntimeError("synthetic rebuild failure"),
            ),
        ):
            result = dashboard.get_decision_context(force=True)

        self.assertFalse(result["ok"])
        self.assertFalse(result["decision_ready"])
        self.assertEqual("DATA_UNVERIFIED", result["rebalance"]["status"])
        self.assertFalse(result["rebalance"]["executable"])
        self.assertNotIn("execution", result["rebalance"])
        self.assertNotIn("risk_reduction_required_cny", result["risk"]["metrics"])


class DashboardDecisionCacheRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        with dashboard.DECISION_LOCK:
            self.saved_state = copy.deepcopy(dashboard.DECISION_STATE)

    def tearDown(self) -> None:
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.clear()
            dashboard.DECISION_STATE.update(self.saved_state)

    @staticmethod
    def _bound_payload(snapshot_id: str) -> dict:
        portfolio = _portfolio()
        return {
            "schema_version": "decision-context.v1",
            "ok": True,
            "decision_ready": False,
            "snapshot_id": snapshot_id,
            "portfolio_binding": {
                "portfolio_id": portfolio["portfolio_id"],
                "portfolio_as_of": portfolio["as_of"],
                "config_mtime_ns": OLD_MTIME,
                "fingerprint_sha256": dashboard.portfolio_fingerprint_sha256(
                    portfolio
                ),
            },
            "events": {"alerts": [{"id": f"event-{snapshot_id}"}]},
            "opportunities": {"items": [{"thscode": "000001.SZ"}]},
        }

    def test_stale_ordinary_read_returns_immediately_and_revalidates_in_background(self) -> None:
        portfolio = _portfolio()
        cached = self._bound_payload("cached-stale")
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=copy.deepcopy(cached),
                monotonic=(
                    dashboard.time.monotonic()
                    - dashboard.DECISION_TTL_SECONDS
                    - 1.0
                ),
                generation=7,
                last_error="",
            )

        with (
            patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(portfolio, [], OLD_MTIME, ""),
            ),
            patch.object(dashboard, "ensure_decision_refresh", return_value=True) as refresh,
            patch.object(dashboard, "_build_decision_context") as build,
        ):
            result = dashboard.get_decision_context(force=False)

        self.assertEqual("cached-stale", result["snapshot_id"])
        self.assertEqual("stale-memory", result["cache"]["source"])
        self.assertFalse(result["cache"]["fresh"])
        self.assertEqual(cached["events"], result["events"])
        self.assertEqual(cached["opportunities"], result["opportunities"])
        refresh.assert_called_once_with()
        build.assert_not_called()

    def test_stale_ordinary_read_never_waits_for_active_build_lock(self) -> None:
        portfolio = _portfolio()
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=self._bound_payload("available-during-build"),
                monotonic=(
                    dashboard.time.monotonic()
                    - dashboard.DECISION_TTL_SECONDS
                    - 1.0
                ),
                generation=9,
                last_error="",
            )

        returned = threading.Event()
        results: list[dict] = []

        def request() -> None:
            results.append(dashboard.get_decision_context(force=False))
            returned.set()

        with (
            patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(portfolio, [], OLD_MTIME, ""),
            ),
            patch.object(
                dashboard, "ensure_decision_refresh", return_value=False
            ) as refresh,
            patch.object(dashboard, "_build_decision_context") as build,
        ):
            self.assertTrue(dashboard.DECISION_BUILD_LOCK.acquire(timeout=1.0))
            try:
                caller = threading.Thread(target=request)
                caller.start()
                completed_without_build_lock = returned.wait(1.0)
            finally:
                dashboard.DECISION_BUILD_LOCK.release()
            caller.join(1.0)

        self.assertTrue(completed_without_build_lock)
        self.assertFalse(caller.is_alive())
        self.assertEqual("available-during-build", results[0]["snapshot_id"])
        self.assertEqual("stale-memory", results[0]["cache"]["source"])
        refresh.assert_called_once_with()
        build.assert_not_called()

    def test_fresh_ordinary_read_does_not_schedule_revalidation(self) -> None:
        portfolio = _portfolio()
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=self._bound_payload("cached-fresh"),
                monotonic=dashboard.time.monotonic(),
                generation=3,
                last_error="",
            )

        with (
            patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(portfolio, [], OLD_MTIME, ""),
            ),
            patch.object(dashboard, "ensure_decision_refresh") as refresh,
            patch.object(dashboard, "_build_decision_context") as build,
        ):
            result = dashboard.get_decision_context(force=False)

        self.assertEqual("cached-fresh", result["snapshot_id"])
        self.assertEqual("memory", result["cache"]["source"])
        self.assertTrue(result["cache"]["fresh"])
        refresh.assert_not_called()
        build.assert_not_called()

    def test_stale_read_survives_background_worker_start_failure(self) -> None:
        portfolio = _portfolio()
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=self._bound_payload("cached-while-worker-unavailable"),
                monotonic=(
                    dashboard.time.monotonic()
                    - dashboard.DECISION_TTL_SECONDS
                    - 1.0
                ),
                generation=5,
                last_error="",
            )

        with (
            patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(portfolio, [], OLD_MTIME, ""),
            ),
            patch.object(
                dashboard,
                "ensure_decision_refresh",
                side_effect=RuntimeError("synthetic thread exhaustion"),
            ),
            patch.object(dashboard, "_build_decision_context") as build,
        ):
            result = dashboard.get_decision_context(force=False)

        self.assertEqual("cached-while-worker-unavailable", result["snapshot_id"])
        self.assertEqual("stale-memory", result["cache"]["source"])
        build.assert_not_called()
        with dashboard.DECISION_LOCK:
            self.assertIn("后台刷新启动失败", dashboard.DECISION_STATE["last_error"])

    def test_concurrent_forced_requests_share_generation_built_while_waiting(self) -> None:
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.update(
                payload=self._bound_payload("before"),
                monotonic=dashboard.time.monotonic(),
                generation=11,
                last_error="",
            )

        build_started = threading.Event()
        release_build = threading.Event()
        second_observed_cache = threading.Event()
        match_count_lock = threading.Lock()
        match_count = 0
        build_calls: list[bool] = []
        results: list[dict] = []
        errors: list[BaseException] = []

        def matches_current_portfolio(payload: dict) -> bool:
            del payload
            nonlocal match_count
            with match_count_lock:
                match_count += 1
                # First caller checks before and after taking the build lock.
                # The third check is the second caller observing generation 11
                # immediately before it queues for that same lock.
                if match_count >= 3:
                    second_observed_cache.set()
            return True

        def build_context(*, force: bool = False) -> dict:
            build_calls.append(force)
            build_started.set()
            if not release_build.wait(2.0):
                raise TimeoutError("test did not release the synthetic build")
            return self._bound_payload("after")

        def request() -> None:
            try:
                results.append(dashboard.get_decision_context(force=True))
            except BaseException as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        with (
            patch.object(
                dashboard,
                "_decision_cache_matches_current_portfolio",
                side_effect=matches_current_portfolio,
            ),
            patch.object(
                dashboard,
                "_build_decision_context",
                side_effect=build_context,
            ),
        ):
            first = threading.Thread(target=request)
            second = threading.Thread(target=request)
            first.start()
            self.assertTrue(build_started.wait(1.0))
            second.start()
            self.assertTrue(second_observed_cache.wait(1.0))
            release_build.set()
            first.join(2.0)
            second.join(2.0)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual([], errors)
        self.assertEqual([True], build_calls)
        self.assertEqual(2, len(results))
        self.assertEqual({"after"}, {item["snapshot_id"] for item in results})
        self.assertEqual(
            {"computed", "coalesced-memory"},
            {item["cache"]["source"] for item in results},
        )
        with dashboard.DECISION_LOCK:
            self.assertEqual(12, dashboard.DECISION_STATE["generation"])


class DashboardDecisionContextTests(unittest.TestCase):
    def _build(
        self,
        snapshot_mock,
        account_snapshot: dict,
        market_news_payload: dict | None = None,
        risk_payload: dict | None = None,
        rebalance_payload: dict | None = None,
        quotes_payload: dict | None = None,
        liquidity_payload: dict | None = None,
        rebalance_callable=None,
    ) -> dict:
        with (
            patch.object(dashboard, "get_quotes_payload", return_value=quotes_payload or _quotes()),
            patch.object(dashboard, "_portfolio_snapshot", snapshot_mock),
            patch.object(dashboard, "get_news_payload", return_value=_news()),
            patch.object(dashboard, "ensure_news_refresh", return_value=False),
            patch.object(
                dashboard,
                "get_market_news_payload",
                return_value=market_news_payload or _market_news(),
            ),
            patch.object(dashboard, "_read_json", side_effect=_fake_read_json),
            patch.object(
                dashboard,
                "get_risk_payload",
                return_value=risk_payload or _risk(account_snapshot),
            ),
            patch.object(
                dashboard,
                "get_liquidity_payload",
                return_value=liquidity_payload or _fake_liquidity(),
            ),
            patch.object(
                dashboard,
                "_decision_imports",
                return_value=(
                    _fake_market_state,
                    _fake_opportunities,
                    _fake_events,
                    rebalance_callable
                    or (
                        (lambda *args, **kwargs: rebalance_payload)
                        if rebalance_payload is not None
                        else _fake_rebalance
                    ),
                ),
            ),
            patch.object(
                dashboard,
                "_cached_position_advice_payload",
                return_value={
                    "schema_version": 1,
                    "payload_type": "portfolio-position-advice.v1",
                    "ok": True,
                    "generated_at": NOW_ISO,
                    "positions": [],
                },
            ),
            patch.object(
                dashboard, "ensure_position_advice_refresh", return_value=True
            ),
        ):
            return dashboard._build_decision_context(force=False)

    def test_stale_account_cannot_be_marked_current(self) -> None:
        old = _portfolio()
        snapshot = unittest.mock.Mock(
            return_value=(copy.deepcopy(old), [], OLD_MTIME, "")
        )

        result = self._build(
            snapshot,
            {"current_verified": True, "verified": False, "stale": True},
        )

        self.assertFalse(result["data_quality"]["account_current"])
        self.assertFalse(result["decision_ready"])

    def test_stale_account_api_strips_all_action_and_rebalance_sizing(self) -> None:
        account = {"current_verified": False, "verified": False, "stale": True}
        leaking_risk = _risk(account)
        leaking_risk.update(
            {
                "ok": False,
                "state": "DATA_UNVERIFIED",
                "metrics": {
                    "nav_cny": 500_000,
                    "risk_reduction_required_cny": 113_297,
                },
                "actions": [
                    {
                        "kind": "REDUCE_EXPOSURE",
                        "title": "仅减仓，卖出 10,000 股，目标权重 5%",
                        "detail": "敞口超限需至少降低约 113,297 元；负债为 195,767 元。",
                        "target_value_cny": 100_000,
                        "order_quantity": 10_000,
                        "nested_sizing": {
                            "quantity": 10_000,
                            "sell_quantity": 10_000,
                            "reduce_amount_cny": 113_297,
                            "proceeds_cny": 80_000,
                        },
                    }
                ],
            }
        )
        leaking_rebalance = {
            "schema_version": 1,
            "status": "READY",
            "executable": True,
            "gate": {"verified": True, "reasons": []},
            "priority_draft": [
                {
                    "rank": 1,
                    "thscode": "000001.SZ",
                    "name": "测试股",
                    "risk_score": 9,
                    "target_value_cny": 100_000,
                }
            ],
            "targets": [{"target_weight_pct": 5, "target_value_cny": 25_000}],
            "adjustments": [{"adjustment_cny": -113_297}],
            "execution": {"orders": [{"side": "SELL", "quantity": 10_000}]},
        }
        result = self._build(
            unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, "")),
            account,
            risk_payload=leaking_risk,
            rebalance_payload=leaking_rebalance,
        )

        self.assertFalse(result["decision_ready"])
        self.assertNotIn("risk_reduction_required_cny", result["risk"]["metrics"])
        risk_actions = json.dumps(result["risk"]["actions"], ensure_ascii=False)
        self.assertNotRegex(risk_actions, r"\d[\d,]*(?:\.\d+)?\s*(?:元|万元|亿元|CNY)")
        self.assertNotRegex(risk_actions, r"\d[\d,]*(?:\.\d+)?\s*(?:股|手)")
        self.assertNotRegex(risk_actions, r"目标(?:权重|仓位)?\s*\d+(?:\.\d+)?\s*%")
        self.assertNotIn("target_value_cny", risk_actions)
        self.assertNotIn("order_quantity", risk_actions)
        for forbidden in ("quantity", "reduce_amount_cny", "proceeds_cny"):
            self.assertNotIn(f'"{forbidden}"', risk_actions)
        self.assertEqual("DATA_UNVERIFIED", result["rebalance"]["status"])
        self.assertFalse(result["rebalance"]["executable"])
        for forbidden in ("targets", "adjustments", "execution", "portfolio_transition"):
            self.assertNotIn(forbidden, result["rebalance"])
        self.assertNotIn(
            "target_value_cny",
            json.dumps(result["rebalance"]["priority_draft"], ensure_ascii=False),
        )

    def test_portfolio_change_during_build_fails_closed(self) -> None:
        old = _portfolio()
        new = _portfolio("portfolio-new")
        snapshot = unittest.mock.Mock(
            side_effect=[
                (copy.deepcopy(old), [], OLD_MTIME, ""),
                (copy.deepcopy(new), [], NEW_MTIME, ""),
            ]
        )

        with self.assertRaisesRegex(RuntimeError, "持仓配置.*发生变化"):
            self._build(
                snapshot,
                {"current_verified": True, "verified": True, "stale": False},
            )

        self.assertEqual(snapshot.call_count, 2)

    def test_quantity_change_during_advice_handoff_fails_second_fence(self) -> None:
        old = _portfolio()
        old["accounts"] = [
            {
                "account_id": "cash",
                "cash": 1_000,
                "debt": 0,
                "positions": [{"thscode": "000001.SZ", "quantity": 100}],
            }
        ]
        changed = copy.deepcopy(old)
        changed["accounts"][0]["positions"][0]["quantity"] = 200
        snapshot = unittest.mock.Mock(
            side_effect=[
                (copy.deepcopy(old), [], OLD_MTIME, ""),
                (copy.deepcopy(old), [], OLD_MTIME, ""),
                (copy.deepcopy(changed), [], OLD_MTIME, ""),
            ]
        )

        with self.assertRaisesRegex(RuntimeError, "建议刷新调度期间发生变化"):
            self._build(
                snapshot,
                {
                    "as_of": old["as_of"],
                    "current_verified": True,
                    "verified": True,
                    "stale": False,
                },
            )

        self.assertEqual(3, snapshot.call_count)

    def test_slow_advice_store_is_not_called_on_decision_request_path(self) -> None:
        snapshot = unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, ""))

        with patch.object(
            dashboard,
            "_update_position_advice",
            side_effect=AssertionError("disk audit must stay off the request path"),
        ) as update:
            result = self._build(
                snapshot,
                {"current_verified": True, "verified": True, "stale": False},
            )

        update.assert_not_called()
        self.assertEqual("green", result["events"]["risk_state"])
        self.assertTrue(result["opportunities"]["ok"])

    def test_market_news_is_bound_to_unified_snapshot(self) -> None:
        snapshot = unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, ""))

        result = self._build(
            snapshot,
            {"current_verified": True, "verified": True, "stale": False},
        )

        self.assertEqual(result["snapshot_id"], result["market_news"]["decision_snapshot_id"])
        self.assertEqual(NOW_ISO, result["as_of"]["market_news"])
        self.assertEqual(result["market_news"]["source_status"], result["sources"]["market_news"])
        self.assertEqual("GOOD", result["data_quality"]["component_status"]["market_news"])

    def test_market_news_content_changes_snapshot_id(self) -> None:
        account = {"current_verified": True, "verified": True, "stale": False}
        first = self._build(
            unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, "")),
            account,
            _market_news(item_id="flash-1"),
        )
        second = self._build(
            unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, "")),
            account,
            _market_news(item_id="flash-2"),
        )

        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])

    def test_liquidity_is_bound_into_snapshot_and_rebalance_input(self) -> None:
        rebalance = unittest.mock.Mock(
            return_value={
                "status": "READY",
                "executable": False,
                "liquidity_gate": {"verified": True, "reasons": []},
            }
        )
        liquidity = _fake_liquidity("c" * 64)

        result = self._build(
            unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, "")),
            {"current_verified": True, "verified": True, "stale": False},
            liquidity_payload=liquidity,
            rebalance_callable=rebalance,
        )

        passed = rebalance.call_args.kwargs["liquidity_payload"]
        self.assertEqual(result["liquidity"], passed)
        self.assertEqual(result["snapshot_id"], passed["decision_snapshot_id"])
        self.assertEqual("GOOD", result["data_quality"]["component_status"]["liquidity"])

        changed = self._build(
            unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, "")),
            {"current_verified": True, "verified": True, "stale": False},
            liquidity_payload=_fake_liquidity("d" * 64),
        )
        self.assertNotEqual(result["snapshot_id"], changed["snapshot_id"])

    def test_single_source_market_news_failure_is_warning_only(self) -> None:
        snapshot = unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, ""))

        result = self._build(
            snapshot,
            {"current_verified": True, "verified": True, "stale": False},
            _market_news(status="degraded"),
        )

        self.assertTrue(result["decision_ready"])
        self.assertEqual("DEGRADED", result["data_quality"]["status"])
        self.assertEqual("DEGRADED", result["data_quality"]["component_status"]["market_news"])
        self.assertTrue(any("全市场快讯" in value for value in result["data_quality"]["warnings"]))
        self.assertFalse(any("全市场快讯" in value for value in result["data_quality"]["errors"]))

    def test_official_quote_divergence_forces_observation_only(self) -> None:
        quotes = _quotes()
        quotes["positions"][0]["official_validation"].update(
            state="divergent", passed=False, deviation_pct=1.25
        )
        quotes["quote_validation"].update(status="critical", decision_verified=False)
        quotes["quote_validation"]["positions"].update(
            passed_count=0,
            verified=False,
            failed_codes=["000001.SZ"],
            states={"divergent": 1},
        )
        result = self._build(
            unittest.mock.Mock(return_value=(_portfolio(), [], OLD_MTIME, "")),
            {"current_verified": True, "verified": True, "stale": False},
            rebalance_payload={
                "status": "READY",
                "executable": True,
                "execution": {"orders": [{"quantity": 100}]},
            },
            quotes_payload=quotes,
        )

        self.assertFalse(result["decision_ready"])
        self.assertFalse(result["data_quality"]["official_quote_validation_verified"])
        self.assertEqual("DATA_UNVERIFIED", result["rebalance"]["status"])
        self.assertFalse(result["rebalance"]["executable"])
        self.assertNotIn("execution", result["rebalance"])
        reasons = result["rebalance"]["gate"]["reasons"]
        self.assertTrue(
            any(reason.get("code") == "OFFICIAL_QUOTE_VALIDATION_FAILED" for reason in reasons)
        )


class DashboardLiquidityCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        with dashboard.LIQUIDITY_LOCK:
            dashboard.LIQUIDITY_STATE.update(
                payload=None,
                input_fingerprint="",
                monotonic=0.0,
                last_error="",
            )

    def tearDown(self) -> None:
        self.setUp()

    @staticmethod
    def payload(_portfolio, _policy, *, generated_at: datetime) -> dict:
        return {
            **_fake_liquidity(),
            "generated_at": generated_at.isoformat(timespec="seconds"),
        }

    def test_cache_reuses_same_bound_inputs_and_invalidates_on_policy_change(self) -> None:
        builder = unittest.mock.Mock(side_effect=self.payload)
        portfolio = {"portfolio_id": "portfolio-old", "as_of": "2026-08-31"}
        policy = {"policy_version": "test-policy"}
        now = datetime.fromisoformat(NOW_ISO)
        with patch.object(dashboard, "_liquidity_builder_import", return_value=builder):
            first = dashboard.get_liquidity_payload(portfolio, policy, now=now)
            second = dashboard.get_liquidity_payload(portfolio, policy, now=now)
            changed = dashboard.get_liquidity_payload(
                portfolio,
                {"policy_version": "test-policy-2"},
                now=now,
            )

        self.assertEqual(2, builder.call_count)
        self.assertEqual("computed", first["cache"]["source"])
        self.assertEqual("memory", second["cache"]["source"])
        self.assertEqual("computed", changed["cache"]["source"])

    def test_builder_failure_is_redacted_and_short_cached(self) -> None:
        builder = unittest.mock.Mock(
            side_effect=RuntimeError("api_key=sk-example-sensitive-token-123456")
        )
        now = datetime.fromisoformat(NOW_ISO)
        with patch.object(dashboard, "_liquidity_builder_import", return_value=builder):
            first = dashboard.get_liquidity_payload({}, {}, now=now)
            second = dashboard.get_liquidity_payload({}, {}, now=now)

        encoded = json.dumps(first, ensure_ascii=False)
        self.assertFalse(first["ok"])
        self.assertNotIn("sk-example", encoded)
        self.assertIn("[REDACTED]", encoded)
        self.assertEqual("memory", second["cache"]["source"])
        self.assertEqual(1, builder.call_count)


class DashboardOfficialQuoteValidationTests(unittest.TestCase):
    @staticmethod
    def provider(**updates) -> dict:
        value = {
            "status": "healthy",
            "stale": False,
            "source_stale": False,
            "source_timestamp": NOW_ISO,
            "age_seconds": 1.0,
            "source_age_seconds": 1.0,
            "last_error": "",
        }
        value.update(updates)
        return value

    def test_stock_classifier_excludes_portfolio_etfs(self) -> None:
        self.assertFalse(
            dashboard._is_a_share_stock(
                {"thscode": "512930.SH", "instrument_type": "etf"}
            )
        )
        self.assertFalse(
            dashboard._is_a_share_stock(
                {"thscode": "159611.SZ", "instrument_type": "etf"}
            )
        )
        self.assertTrue(dashboard._is_a_share_stock({"thscode": "688545.SH"}))

    def test_matched_and_divergent_prices_have_explicit_tolerance(self) -> None:
        matched = dashboard._quote_validation(
            thscode="600000.SH",
            is_stock=True,
            public_quote={"price": 10.01},
            public_stale=False,
            official_quote={"price": 10.0},
            provider=self.provider(),
        )
        divergent = dashboard._quote_validation(
            thscode="600000.SH",
            is_stock=True,
            public_quote={"price": 10.5},
            public_stale=False,
            official_quote={"price": 10.0},
            provider=self.provider(),
        )

        self.assertEqual("matched", matched["state"])
        self.assertTrue(matched["passed"])
        self.assertEqual("divergent", divergent["state"])
        self.assertFalse(divergent["passed"])
        self.assertGreater(divergent["deviation_pct"], divergent["tolerance_pct"])

    def test_fallback_requires_fresh_official_timestamp(self) -> None:
        fresh = dashboard._quote_validation(
            thscode="600000.SH",
            is_stock=True,
            public_quote=None,
            public_stale=True,
            official_quote={"price": 10.0},
            provider=self.provider(),
        )
        stale = dashboard._quote_validation(
            thscode="600000.SH",
            is_stock=True,
            public_quote=None,
            public_stale=True,
            official_quote={"price": 10.0},
            provider=self.provider(stale=True, source_stale=True),
        )

        self.assertEqual("official_fallback", fresh["state"])
        self.assertTrue(fresh["passed"])
        self.assertEqual("official_unavailable", stale["state"])
        self.assertFalse(stale["passed"])


class DashboardMarketNewsCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path_patch = patch.object(
            dashboard,
            "MARKET_NEWS_CACHE_PATH",
            Path(self.directory.name) / "market-news.json",
        )
        self.path_patch.start()
        with dashboard.MARKET_NEWS_LOCK:
            self.saved_state = copy.deepcopy(dashboard.MARKET_NEWS_STATE)
            dashboard.MARKET_NEWS_STATE.update(
                payload=None,
                monotonic=0.0,
                last_attempt_monotonic=0.0,
                next_retry_monotonic=0.0,
                refreshing=False,
                last_error="",
            )
        with dashboard.EM_THROTTLE_LOCK:
            self.saved_em_last_call = dashboard.EM_LAST_CALL
            self.saved_em_circuits = copy.deepcopy(dashboard.EM_CIRCUITS)
            dashboard.EM_LAST_CALL = 0.0
            dashboard.EM_CIRCUITS.clear()

    def tearDown(self) -> None:
        with dashboard.MARKET_NEWS_LOCK:
            dashboard.MARKET_NEWS_STATE.clear()
            dashboard.MARKET_NEWS_STATE.update(self.saved_state)
        with dashboard.EM_THROTTLE_LOCK:
            dashboard.EM_LAST_CALL = self.saved_em_last_call
            dashboard.EM_CIRCUITS.clear()
            dashboard.EM_CIRCUITS.update(self.saved_em_circuits)
        self.path_patch.stop()
        self.directory.cleanup()

    @staticmethod
    def _collector_success(status: str = "healthy") -> dict:
        payload = _market_news(status=status)
        return {
            key: copy.deepcopy(payload[key])
            for key in (
                "schema_version",
                "ok",
                "degraded",
                "status",
                "generated_at",
                "latest_event_at",
                "source_status",
                "source_count",
                "item_count",
                "items",
            )
        }

    @staticmethod
    def _collector_failure(eastmoney_error: str = "HTTP 503") -> dict:
        return {
            "schema_version": "market-news.v1",
            "ok": False,
            "degraded": True,
            "status": "unavailable",
            "generated_at": NOW_ISO,
            "source_status": {
                "cls": {"ok": False, "count": 0, "error": "timeout"},
                "eastmoney": {"ok": False, "count": 0, "error": eastmoney_error},
            },
            "source_count": 0,
            "item_count": 0,
            "items": [],
        }

    def test_success_is_persisted_with_valid_fingerprint(self) -> None:
        with (
            patch.object(dashboard, "_now", return_value=datetime.fromisoformat(NOW_ISO)),
            patch.object(
                dashboard.market_news_module,
                "fetch_market_news",
                return_value=self._collector_success(),
            ),
        ):
            dashboard._refresh_market_news()

        persisted = json.loads(dashboard.MARKET_NEWS_CACHE_PATH.read_text(encoding="utf-8"))
        self.assertTrue(persisted["ok"])
        self.assertEqual(NOW_ISO, persisted["last_success_at"])
        self.assertEqual(NOW_ISO, persisted["latest_event_at"])
        self.assertEqual(
            dashboard._market_news_content_fingerprint(persisted["items"]),
            persisted["content_fingerprint"],
        )

    def test_dual_failure_retains_last_success_without_advancing_freshness(self) -> None:
        fixed_now = datetime.fromisoformat(NOW_ISO)
        with (
            patch.object(dashboard, "_now", return_value=fixed_now),
            patch.object(
                dashboard.market_news_module,
                "fetch_market_news",
                return_value=self._collector_success(),
            ),
        ):
            dashboard._refresh_market_news()
        with dashboard.MARKET_NEWS_LOCK:
            before = copy.deepcopy(dashboard.MARKET_NEWS_STATE["payload"])
            monotonic = dashboard.MARKET_NEWS_STATE["monotonic"]

        with (
            patch.object(dashboard, "_now", return_value=fixed_now),
            patch.object(
                dashboard.market_news_module,
                "fetch_market_news",
                return_value=self._collector_failure(),
            ),
        ):
            dashboard._refresh_market_news()

        with dashboard.MARKET_NEWS_LOCK:
            failed = copy.deepcopy(dashboard.MARKET_NEWS_STATE["payload"])
            self.assertEqual(monotonic, dashboard.MARKET_NEWS_STATE["monotonic"])
        self.assertFalse(failed["ok"])
        self.assertEqual("stale", failed["status"])
        self.assertTrue(failed["stale"])
        self.assertEqual(before["items"], failed["items"])
        self.assertEqual(before["last_success_at"], failed["last_success_at"])
        self.assertEqual(before["latest_event_at"], failed["latest_event_at"])
        self.assertEqual(before["content_fingerprint"], failed["content_fingerprint"])
        self.assertGreaterEqual(len(failed["errors"]), 2)
        persisted = json.loads(dashboard.MARKET_NEWS_CACHE_PATH.read_text(encoding="utf-8"))
        self.assertTrue(persisted["ok"], "failed refresh must not overwrite last-success disk cache")

    def test_cold_start_rejects_wrong_schema_and_accepts_valid_cache(self) -> None:
        dashboard.MARKET_NEWS_CACHE_PATH.write_text(
            json.dumps({"schema_version": "market-news.v0", "ok": True}),
            encoding="utf-8",
        )
        self.assertFalse(dashboard._load_persisted_market_news())
        with dashboard.MARKET_NEWS_LOCK:
            self.assertIsNone(dashboard.MARKET_NEWS_STATE["payload"])

        valid = _market_news()
        dashboard.MARKET_NEWS_CACHE_PATH.write_text(json.dumps(valid), encoding="utf-8")
        with patch.object(dashboard, "_now", return_value=datetime.fromisoformat(NOW_ISO)):
            self.assertTrue(dashboard._load_persisted_market_news())

    def test_expired_cache_is_served_as_stale_and_not_ok(self) -> None:
        with dashboard.MARKET_NEWS_LOCK:
            dashboard.MARKET_NEWS_STATE.update(
                payload=_market_news(),
                monotonic=time.monotonic()
                - dashboard.MARKET_NEWS_TTL_SECONDS
                - dashboard.MARKET_NEWS_STALE_GRACE_SECONDS
                - 1,
                refreshing=False,
                last_error="",
            )
        with patch.object(dashboard, "ensure_market_news_refresh", return_value=False):
            payload = dashboard.get_market_news_payload()

        self.assertFalse(payload["ok"])
        self.assertTrue(payload["stale"])
        self.assertEqual("stale", payload["status"])
        self.assertEqual(120.0, payload["ttl_seconds"])

    def test_refresh_is_single_flight(self) -> None:
        with patch.object(dashboard.threading, "Thread") as thread:
            self.assertTrue(dashboard.ensure_market_news_refresh())
            self.assertFalse(dashboard.ensure_market_news_refresh())

        thread.assert_called_once()
        thread.return_value.start.assert_called_once()

    def test_market_news_injects_shared_transport_and_derives_latest_event(self) -> None:
        collector = self._collector_success()
        collector.pop("latest_event_at")
        collector["items"] = [
            {**collector["items"][0], "published_at": "invalid"},
            {**collector["items"][0], "id": "later", "published_at": NOW_ISO},
        ]
        with (
            patch.object(dashboard, "_now", return_value=datetime.fromisoformat(NOW_ISO)),
            patch.object(
                dashboard.market_news_module,
                "fetch_market_news",
                return_value=collector,
            ) as fetch_market_news,
        ):
            dashboard._refresh_market_news()

        fetch_market_news.assert_called_once_with(fetch=dashboard._market_news_fetch)
        with dashboard.MARKET_NEWS_LOCK:
            payload = copy.deepcopy(dashboard.MARKET_NEWS_STATE["payload"])
        self.assertEqual(NOW_ISO, payload["latest_event_at"])

    def test_market_and_position_news_share_eastmoney_lock_session_and_clock(self) -> None:
        response = unittest.mock.Mock()
        lock_states: list[bool] = []
        urls: list[str] = []

        def em_get(url, **_kwargs):
            lock_states.append(dashboard.EM_THROTTLE_LOCK.locked())
            urls.append(url)
            return response

        dashboard.EM_LAST_CALL = 0.0
        with (
            patch.object(dashboard.time, "monotonic", side_effect=[100.0, 100.1, 100.2, 100.3]),
            patch.object(dashboard.time, "sleep"),
            patch.object(dashboard.EM_SESSION, "get", side_effect=em_get),
            patch.object(dashboard.NEWS_SESSION, "get") as news_get,
        ):
            self.assertIs(
                response,
                dashboard._market_news_fetch(
                    dashboard.market_news_module.EASTMONEY_URL,
                    params={"pageSize": "1"},
                ),
            )
            self.assertEqual(100.1, dashboard.EM_LAST_CALL)
            self.assertIs(response, dashboard._em_get({"cb": "test"}))
            self.assertEqual(100.3, dashboard.EM_LAST_CALL)
            self.assertIs(
                news_get.return_value,
                dashboard._market_news_fetch(dashboard.market_news_module.CLS_URL),
            )

        self.assertEqual(
            [dashboard.market_news_module.EASTMONEY_URL, dashboard.EASTMONEY_SEARCH],
            urls,
        )
        self.assertEqual([True, True], lock_states)
        news_get.assert_called_once()
        self.assertEqual(100.3, dashboard.EM_LAST_CALL, "CLS must not advance Eastmoney clock")

    def test_normal_failure_cools_down_for_sixty_seconds_even_when_forced(self) -> None:
        with (
            patch.object(dashboard, "_now", return_value=datetime.fromisoformat(NOW_ISO)),
            patch.object(dashboard.time, "monotonic", return_value=500.0),
            patch.object(
                dashboard.market_news_module,
                "fetch_market_news",
                return_value=self._collector_failure(),
            ),
        ):
            dashboard._refresh_market_news()

        with dashboard.MARKET_NEWS_LOCK:
            self.assertEqual(500.0, dashboard.MARKET_NEWS_STATE["last_attempt_monotonic"])
            self.assertEqual(560.0, dashboard.MARKET_NEWS_STATE["next_retry_monotonic"])

        with (
            patch.object(dashboard.time, "monotonic", return_value=559.9),
            patch.object(dashboard.threading, "Thread") as thread,
        ):
            self.assertFalse(dashboard.ensure_market_news_refresh(force=True))
        thread.assert_not_called()

        with (
            patch.object(dashboard.time, "monotonic", return_value=560.0),
            patch.object(dashboard.threading, "Thread") as thread,
        ):
            self.assertTrue(dashboard.ensure_market_news_refresh(force=True))
        thread.return_value.start.assert_called_once()

    def test_http_403_and_429_cool_down_for_thirty_minutes(self) -> None:
        for status_code in (403, 429):
            with self.subTest(status_code=status_code):
                with dashboard.MARKET_NEWS_LOCK:
                    dashboard.MARKET_NEWS_STATE.update(
                        payload=None,
                        monotonic=0.0,
                        last_attempt_monotonic=0.0,
                        next_retry_monotonic=0.0,
                        refreshing=False,
                        last_error="",
                    )
                with (
                    patch.object(dashboard, "_now", return_value=datetime.fromisoformat(NOW_ISO)),
                    patch.object(dashboard.time, "monotonic", return_value=1_000.0),
                    patch.object(
                        dashboard.market_news_module,
                        "fetch_market_news",
                        return_value=self._collector_failure(f"HTTP {status_code}"),
                    ),
                ):
                    dashboard._refresh_market_news()
                with dashboard.MARKET_NEWS_LOCK:
                    self.assertEqual(
                        2_800.0, dashboard.MARKET_NEWS_STATE["next_retry_monotonic"]
                    )
                with (
                    patch.object(dashboard.time, "monotonic", return_value=2_799.9),
                    patch.object(dashboard.threading, "Thread") as thread,
                ):
                    self.assertFalse(dashboard.ensure_market_news_refresh(force=True))
                thread.assert_not_called()

    def test_success_clears_circuit_breaker_and_retry_is_observable(self) -> None:
        with dashboard.MARKET_NEWS_LOCK:
            dashboard.MARKET_NEWS_STATE["next_retry_monotonic"] = 900.0
        with (
            patch.object(dashboard, "_now", return_value=datetime.fromisoformat(NOW_ISO)),
            patch.object(dashboard.time, "monotonic", return_value=100.0),
            patch.object(
                dashboard.market_news_module,
                "fetch_market_news",
                return_value=self._collector_success(),
            ),
        ):
            dashboard._refresh_market_news()
        with dashboard.MARKET_NEWS_LOCK:
            self.assertEqual(0.0, dashboard.MARKET_NEWS_STATE["next_retry_monotonic"])

        with dashboard.MARKET_NEWS_LOCK:
            dashboard.MARKET_NEWS_STATE["next_retry_monotonic"] = 130.0
        with (
            patch.object(dashboard.time, "monotonic", return_value=100.0),
            patch.object(dashboard, "ensure_market_news_refresh", return_value=False),
        ):
            payload = dashboard.get_market_news_payload()
            with patch.object(
                dashboard,
                "_portfolio_snapshot",
                return_value=(_portfolio(), [], OLD_MTIME, ""),
            ):
                health = dashboard.get_health_payload()
        self.assertEqual(30.0, payload["retry_after_seconds"])
        self.assertEqual(30.0, health["market_news"]["retry_after_seconds"])

    def test_cold_payload_and_health_are_structured(self) -> None:
        with patch.object(dashboard, "ensure_market_news_refresh", return_value=False):
            payload = dashboard.get_market_news_payload()
        self.assertEqual("market-news.v1", payload["schema_version"])
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["stale"])
        self.assertEqual([], payload["items"])

        with patch.object(
            dashboard,
            "_portfolio_snapshot",
            return_value=(_portfolio(), [], OLD_MTIME, ""),
        ):
            health = dashboard.get_health_payload()
        self.assertIn("market_news", health)
        self.assertEqual(120.0, health["market_news"]["ttl_seconds"])
        self.assertIn("liquidity", health)
        self.assertEqual(dashboard.LIQUIDITY_TTL_SECONDS, health["liquidity"]["ttl_seconds"])


class DashboardQuoteRefreshGateTests(unittest.TestCase):
    CLOSED_PROFILE = {
        "phase": "weekend",
        "quote_refresh_enabled": False,
        "quote_seconds": 900.0,
    }

    def setUp(self) -> None:
        with dashboard.QUOTE_LOCK:
            self.saved_quote_cache = copy.deepcopy(dashboard.QUOTE_CACHE)
            dashboard.QUOTE_CACHE.update(
                payload=None,
                monotonic=0.0,
                last_error="",
                refreshing=False,
                final_capture_attempt_monotonic=0.0,
            )
        with dashboard.DECISION_LOCK:
            self.saved_decision_state = copy.deepcopy(dashboard.DECISION_STATE)
            dashboard.DECISION_STATE.update(
                payload=None,
                monotonic=0.0,
                generation=0,
                last_error="",
            )

    def tearDown(self) -> None:
        with dashboard.QUOTE_LOCK:
            dashboard.QUOTE_CACHE.clear()
            dashboard.QUOTE_CACHE.update(self.saved_quote_cache)
        with dashboard.DECISION_LOCK:
            dashboard.DECISION_STATE.clear()
            dashboard.DECISION_STATE.update(self.saved_decision_state)

    def _seed_quotes(self, *, monotonic: float = 10.0) -> None:
        with dashboard.QUOTE_LOCK:
            dashboard.QUOTE_CACHE.update(
                payload=_quotes(),
                monotonic=monotonic,
                last_error="",
                refreshing=False,
            )

    def _seed_quote_time(self, iso: str) -> None:
        payload = _quotes()
        payload["generated_at"] = iso
        payload["market_status"]["quote_time"] = iso
        payload["positions"][0]["quote_time"] = iso
        with dashboard.QUOTE_LOCK:
            dashboard.QUOTE_CACHE.update(
                payload=payload,
                monotonic=10.0,
                last_error="",
                refreshing=False,
                final_capture_attempt_monotonic=0.0,
            )

    @staticmethod
    def _fresh_final_close_quotes() -> dict:
        fresh = _quotes()
        quote_time = "2026-12-11T16:14:49+08:00"
        fresh["generated_at"] = quote_time
        fresh["market_status"]["quote_time"] = quote_time
        fresh["positions"][0]["quote_time"] = quote_time
        return fresh

    @staticmethod
    def _inline_thread(target, **_kwargs):
        thread = unittest.mock.Mock()
        thread.start.side_effect = target
        return thread

    def test_post_close_final_close_capture_is_one_shot(self) -> None:
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        with patch.object(dashboard, "_now", return_value=after_close):
            self.assertTrue(dashboard._final_close_capture_due(after_close))
            self.assertTrue(dashboard._quote_refresh_enabled(after_close))

        self._seed_quote_time("2026-12-11T16:14:49+08:00")
        with patch.object(dashboard, "_now", return_value=after_close):
            self.assertFalse(dashboard._final_close_capture_due(after_close))
            self.assertFalse(dashboard._quote_refresh_enabled(after_close))

    def test_final_close_capture_waits_for_settlement_buffer(self) -> None:
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        just_closed = datetime.fromisoformat("2026-12-11T15:00:30+08:00")
        settled = datetime.fromisoformat("2026-12-11T15:01:30+08:00")
        with patch.object(dashboard, "_now", return_value=just_closed):
            self.assertFalse(dashboard._final_close_capture_due(just_closed))
        with patch.object(dashboard, "_now", return_value=settled):
            self.assertTrue(dashboard._final_close_capture_due(settled))

    def test_final_close_capture_ignores_a_previous_session_cache(self) -> None:
        self._seed_quote_time("2026-12-10T14:59:52+08:00")
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        with patch.object(dashboard, "_now", return_value=after_close):
            self.assertFalse(dashboard._final_close_capture_due(after_close))

    def test_final_close_capture_retry_is_throttled(self) -> None:
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        with patch.object(dashboard, "_now", return_value=after_close):
            with dashboard.QUOTE_LOCK:
                dashboard.QUOTE_CACHE["final_capture_attempt_monotonic"] = 900.0
            with patch.object(dashboard.time, "monotonic", return_value=1000.0):
                self.assertFalse(dashboard._final_close_capture_due(after_close))
            with patch.object(dashboard.time, "monotonic", return_value=1201.0):
                self.assertTrue(dashboard._final_close_capture_due(after_close))

    def test_post_close_async_capture_reaches_build_and_publishes(self) -> None:
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        fresh = self._fresh_final_close_quotes()
        snapshot = (_portfolio(), [], OLD_MTIME, "")
        with (
            patch.object(dashboard, "_now", return_value=after_close),
            patch.object(dashboard, "_background_refresh_profile", return_value=self.CLOSED_PROFILE),
            patch.object(dashboard.time, "monotonic", return_value=1000.0),
            patch.object(dashboard, "_build_quotes_payload", return_value=fresh) as build,
            patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
            patch.object(dashboard, "_record_intraday_pnl_snapshot"),
            patch.object(dashboard, "_record_extra_intraday_snapshots"),
            patch.object(dashboard, "_record_portfolio_performance"),
            patch.object(dashboard, "_persist_quote_cache"),
            patch.object(dashboard.auto_paper_module, "run_all_strategies"),
            patch.object(dashboard.threading, "Thread", side_effect=self._inline_thread),
        ):
            self.assertTrue(dashboard.ensure_quote_refresh(force=True))

        build.assert_called_once_with()
        with dashboard.QUOTE_LOCK:
            self.assertEqual(fresh, dashboard.QUOTE_CACHE["payload"])
            self.assertFalse(dashboard.QUOTE_CACHE["refreshing"])
            self.assertEqual(1000.0, dashboard.QUOTE_CACHE["final_capture_attempt_monotonic"])

    def test_post_close_async_failure_is_throttled_then_retried(self) -> None:
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        with (
            patch.object(dashboard, "_now", return_value=after_close),
            patch.object(dashboard, "_background_refresh_profile", return_value=self.CLOSED_PROFILE),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=RuntimeError("quote source unavailable"),
            ) as build,
            patch.object(dashboard.threading, "Thread", side_effect=self._inline_thread),
        ):
            with patch.object(dashboard.time, "monotonic", return_value=1000.0):
                self.assertTrue(dashboard.ensure_quote_refresh(force=True))
                self.assertFalse(dashboard.ensure_quote_refresh(force=True))
            with patch.object(dashboard.time, "monotonic", return_value=1301.0):
                self.assertTrue(dashboard.ensure_quote_refresh(force=True))

        self.assertEqual(2, build.call_count)
        with dashboard.QUOTE_LOCK:
            self.assertEqual(1301.0, dashboard.QUOTE_CACHE["final_capture_attempt_monotonic"])
            self.assertFalse(dashboard.QUOTE_CACHE["refreshing"])

    def test_post_close_sync_capture_builds_and_publishes(self) -> None:
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        fresh = self._fresh_final_close_quotes()
        snapshot = (_portfolio(), [], OLD_MTIME, "")
        with (
            patch.object(dashboard, "_now", return_value=after_close),
            patch.object(dashboard, "_background_refresh_profile", return_value=self.CLOSED_PROFILE),
            patch.object(dashboard.time, "monotonic", return_value=1000.0),
            patch.object(dashboard, "_build_quotes_payload", return_value=fresh) as build,
            patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
            patch.object(dashboard, "_record_intraday_pnl_snapshot"),
            patch.object(dashboard, "_record_extra_intraday_snapshots"),
            patch.object(dashboard, "_record_portfolio_performance"),
            patch.object(dashboard, "_persist_quote_cache"),
            patch.object(dashboard.auto_paper_module, "run_all_strategies"),
        ):
            self.assertTrue(dashboard._refresh_quotes_synchronously())

        build.assert_called_once_with()
        with dashboard.QUOTE_LOCK:
            self.assertEqual(fresh, dashboard.QUOTE_CACHE["payload"])
            self.assertEqual(1000.0, dashboard.QUOTE_CACHE["final_capture_attempt_monotonic"])

    def test_post_close_sync_failure_is_throttled_then_retried(self) -> None:
        self._seed_quote_time("2026-12-11T14:59:52+08:00")
        after_close = datetime.fromisoformat("2026-12-11T22:50:00+08:00")
        with (
            patch.object(dashboard, "_now", return_value=after_close),
            patch.object(dashboard, "_background_refresh_profile", return_value=self.CLOSED_PROFILE),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=RuntimeError("quote source unavailable"),
            ) as build,
        ):
            with patch.object(dashboard.time, "monotonic", return_value=1000.0):
                self.assertFalse(dashboard._refresh_quotes_synchronously())
                self.assertFalse(dashboard._refresh_quotes_synchronously())
            with patch.object(dashboard.time, "monotonic", return_value=1301.0):
                self.assertFalse(dashboard._refresh_quotes_synchronously())

        self.assertEqual(2, build.call_count)
        with dashboard.QUOTE_LOCK:
            self.assertEqual(1301.0, dashboard.QUOTE_CACHE["final_capture_attempt_monotonic"])

    def test_force_cannot_start_async_or_sync_capture_while_closed(self) -> None:
        with (
            patch.object(
                dashboard,
                "_background_refresh_profile",
                return_value=self.CLOSED_PROFILE,
            ),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=AssertionError("closed phase must not perform quote network I/O"),
            ) as build,
            patch.object(dashboard.threading, "Thread") as thread,
        ):
            self.assertFalse(dashboard.ensure_quote_refresh(force=True))
            self.assertFalse(dashboard._refresh_quotes_synchronously())

        build.assert_not_called()
        thread.assert_not_called()
        with dashboard.QUOTE_LOCK:
            self.assertFalse(dashboard.QUOTE_CACHE["refreshing"])

    def test_session_boundary_is_rechecked_after_refresh_lock(self) -> None:
        with (
            patch.object(dashboard, "_quote_refresh_enabled", side_effect=[True, False]),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=AssertionError("I/O must not start after crossing close"),
            ) as build,
        ):
            self.assertFalse(dashboard._refresh_quotes_synchronously())
        build.assert_not_called()

        with dashboard.QUOTE_LOCK:
            dashboard.QUOTE_CACHE["refreshing"] = True
        with (
            patch.object(dashboard, "_quote_refresh_enabled", side_effect=[True, False]),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=AssertionError("worker must recheck after lock"),
            ) as build,
        ):
            dashboard._quote_worker()
        build.assert_not_called()
        with dashboard.QUOTE_LOCK:
            self.assertFalse(dashboard.QUOTE_CACHE["refreshing"])

    def test_closed_force_returns_last_cache_without_rewriting_quote_time(self) -> None:
        self._seed_quotes()
        closed_now = datetime.fromisoformat("2026-09-05T10:00:00+08:00")
        with (
            patch.object(
                dashboard,
                "_background_refresh_profile",
                return_value=self.CLOSED_PROFILE,
            ),
            patch.object(dashboard, "_now", return_value=closed_now),
            patch.object(dashboard.time, "monotonic", return_value=1000.0),
            patch.object(dashboard, "_refresh_portfolio_config_if_changed", return_value=False),
            patch.object(dashboard, "PORTFOLIO_MTIME_NS", OLD_MTIME),
            patch.object(dashboard, "_attach_position_advice", side_effect=lambda payload: payload),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=AssertionError("closed force must use cache"),
            ) as build,
            patch.object(dashboard.threading, "Thread") as thread,
        ):
            payload = dashboard.get_quotes_payload(force=True)

        build.assert_not_called()
        thread.assert_not_called()
        self.assertTrue(payload["ok"])
        self.assertEqual(NOW_ISO, payload["market_status"]["quote_time"])
        self.assertEqual("closed", payload["market_status"]["state"])
        self.assertEqual("stale-memory", payload["cache"]["source"])
        self.assertFalse(payload["cache"]["refreshing"])
        self.assertFalse(payload["cache"]["expired"])
        self.assertEqual(1, len(payload["positions"]))

    def test_closed_cold_start_is_truthful_and_network_silent(self) -> None:
        closed_now = datetime.fromisoformat("2026-09-05T10:00:00+08:00")
        with (
            patch.object(
                dashboard,
                "_background_refresh_profile",
                return_value=self.CLOSED_PROFILE,
            ),
            patch.object(dashboard, "_now", return_value=closed_now),
            patch.object(dashboard, "_refresh_portfolio_config_if_changed", return_value=False),
            patch.object(dashboard, "PORTFOLIO_MTIME_NS", OLD_MTIME),
            patch.object(dashboard, "_attach_position_advice", side_effect=lambda payload: payload),
            patch.object(
                dashboard.HITHINK_QUOTE_PROVIDER,
                "snapshot",
                return_value={"refreshing": False, "quotes": {}},
            ),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=AssertionError("closed cold start must not fetch quotes"),
            ) as build,
            patch.object(dashboard.threading, "Thread") as thread,
        ):
            payload = dashboard.get_quotes_payload(force=True)

        build.assert_not_called()
        thread.assert_not_called()
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["cache"]["refreshing"])
        self.assertIn("非交易时段", payload["errors"][0])

    def test_successful_live_capture_publishes_and_persists_once(self) -> None:
        fresh = _quotes()
        live_profile = {"phase": "open", "quote_refresh_enabled": True}
        snapshot = (_portfolio(), [], OLD_MTIME, "")
        with (
            patch.object(dashboard, "_background_refresh_profile", return_value=live_profile),
            patch.object(dashboard, "_build_quotes_payload", return_value=fresh),
            patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
            patch.object(dashboard, "_record_intraday_pnl_snapshot"),
            patch.object(dashboard, "_persist_quote_cache") as persist,
        ):
            self.assertTrue(dashboard._refresh_quotes_synchronously())

        persist.assert_called_once_with(fresh)
        with dashboard.QUOTE_LOCK:
            self.assertEqual(fresh, dashboard.QUOTE_CACHE["payload"])

    def test_single_file_cache_survives_restart_and_rejects_config_mismatch(self) -> None:
        now = datetime.fromisoformat("2026-08-31T12:05:00+08:00")
        snapshot = (_portfolio(), [], OLD_MTIME, "")
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "dashboard-quote-cache.json"
            first = _quotes()
            second = _quotes()
            valid_quote_time = "2026-08-31T11:00:00+08:00"
            for payload in (first, second):
                payload["generated_at"] = valid_quote_time
                payload["market_status"]["quote_time"] = valid_quote_time
                payload["positions"][0]["quote_time"] = valid_quote_time
            second["positions"][0]["price"] = 10.5
            with (
                patch.object(dashboard, "QUOTE_CACHE_PATH", cache_path),
                patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
                patch.object(dashboard, "_now", return_value=now),
            ):
                dashboard._persist_quote_cache(first)
                dashboard._persist_quote_cache(second)
                self.assertEqual([cache_path], list(Path(directory).iterdir()))
                with dashboard.QUOTE_LOCK:
                    dashboard.QUOTE_CACHE.update(
                        payload=None,
                        monotonic=0.0,
                        last_error="",
                        refreshing=False,
                    )
                self.assertTrue(dashboard._load_persisted_quote_cache())

            with dashboard.QUOTE_LOCK:
                self.assertEqual(10.5, dashboard.QUOTE_CACHE["payload"]["positions"][0]["price"])
                dashboard.QUOTE_CACHE.update(payload=None, monotonic=0.0)

            mismatched = (_portfolio("portfolio-new"), [], NEW_MTIME, "")
            with (
                patch.object(dashboard, "QUOTE_CACHE_PATH", cache_path),
                patch.object(dashboard, "_portfolio_snapshot", return_value=mismatched),
                patch.object(dashboard, "_now", return_value=now),
            ):
                self.assertFalse(dashboard._load_persisted_quote_cache())
            with dashboard.QUOTE_LOCK:
                self.assertIsNone(dashboard.QUOTE_CACHE["payload"])

    def test_persisted_quote_cache_accepts_post_close_settlement_timestamp(self) -> None:
        payload = _quotes()
        payload["generated_at"] = "2026-08-31T16:14:00+08:00"
        payload["market_status"]["quote_time"] = "2026-08-31T16:14:00+08:00"
        payload["positions"][0]["quote_time"] = "2026-08-31T16:14:00+08:00"
        snapshot = (_portfolio(), [], OLD_MTIME, "")
        with (
            patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
            patch.object(
                dashboard,
                "_now",
                return_value=datetime.fromisoformat("2026-08-31T18:00:00+08:00"),
            ),
        ):
            envelope = dashboard._quote_cache_envelope(payload)

        self.assertEqual("2026-08-31T16:14:00+08:00", envelope["quote_time"])

    def test_persisted_quote_cache_rejects_deep_after_hours_quote_time(self) -> None:
        payload = _quotes()
        payload["generated_at"] = "2026-08-31T20:00:00+08:00"
        payload["market_status"]["quote_time"] = "2026-08-31T20:00:00+08:00"
        payload["positions"][0]["quote_time"] = "2026-08-31T20:00:00+08:00"
        snapshot = (_portfolio(), [], OLD_MTIME, "")
        with (
            patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
            patch.object(
                dashboard,
                "_now",
                return_value=datetime.fromisoformat("2026-08-31T21:00:00+08:00"),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "outside an A-share quote session"):
                dashboard._quote_cache_envelope(payload)

    def test_closed_start_recovers_display_quotes_from_verified_local_point(self) -> None:
        portfolio = {
            "portfolio_id": "local-recovery",
            "as_of": "2026-08-28",
            "accounts": [
                {
                    "account_id": "cash",
                    "account_type": "cash",
                    "cash": 1000.0,
                    "debt": 0.0,
                    "positions": [],
                }
            ],
        }
        configured = [
            {
                "account_id": "cash",
                "account_type": "cash",
                "thscode": "000001.SZ",
                "symbol": "sz000001",
                "code": "000001",
                "name": "平安银行",
                "instrument_type": "stock",
                "industry": "银行",
                "theme": "bank",
                "quantity": 100,
                "available": 100,
            }
        ]
        point = {
            "portfolio_id": "local-recovery",
            "trade_date": "2026-09-01",
            "observed_at": "2026-09-01T14:57:20+08:00",
            "sequence": 3,
            "record_hash": "a" * 64,
            "account_snapshot": {
                "as_of": "2026-08-28",
                "verified": False,
                "values_are_estimates": True,
            },
            "positions": [
                {
                    "thscode": "000001.SZ",
                    "price": 12.0,
                    "last_close": 11.5,
                    "quote_at": "2026-09-01T14:57:15+08:00",
                    "quote_source": "腾讯财经",
                    "quote_verified": True,
                }
            ],
        }
        now = datetime.fromisoformat("2026-09-01T18:00:00+08:00")
        snapshot = (portfolio, configured, OLD_MTIME, "")
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "dashboard-quote-cache.json"
            with (
                patch.object(dashboard, "QUOTE_CACHE_PATH", cache_path),
                patch.object(dashboard, "_quote_refresh_enabled", return_value=False),
                patch.object(dashboard, "_portfolio_snapshot", return_value=snapshot),
                patch.object(dashboard, "_latest_local_intraday_point", return_value=point),
                patch.object(dashboard, "_load_watchlist_items", return_value=({}, [])),
                patch.object(
                    dashboard,
                    "_recovered_markets_and_watchlist",
                    return_value=({"indices": [], "breadth": {}, "global": []}, [], []),
                ),
                patch.object(dashboard, "_now", return_value=now),
                patch.object(
                    dashboard,
                    "_build_quotes_payload",
                    side_effect=AssertionError("local recovery must not fetch providers"),
                ) as network_build,
            ):
                self.assertTrue(dashboard._recover_quote_cache_from_local_snapshots())

            network_build.assert_not_called()
            self.assertTrue(cache_path.is_file())
            with dashboard.QUOTE_LOCK:
                recovered = copy.deepcopy(dashboard.QUOTE_CACHE["payload"])
            self.assertEqual("2026-09-01T14:57:15+08:00", recovered["market_status"]["quote_time"])
            self.assertEqual(1, recovered["portfolio"]["quote_coverage_count"])
            self.assertEqual(50.0, recovered["positions"][0]["daily_pnl"])
            self.assertFalse(recovered["quote_validation"]["decision_verified"])
            self.assertFalse(recovered["recovery"]["network_io"])

    def test_intraday_recovery_binding_rejects_quantity_and_after_hours_tampering(self) -> None:
        portfolio = {
            "portfolio_id": "binding-test",
            "as_of": "2026-08-28",
            "accounts": [
                {
                    "account_id": "cash",
                    "account_type": "cash",
                    "positions": [],
                }
            ],
        }
        configured = [
            {
                "account_id": "cash",
                "account_type": "cash",
                "thscode": "000001.SZ",
                "quantity": 100,
            }
        ]
        point = {
            "portfolio_id": "binding-test",
            "observed_at": "2026-09-01T14:57:20+08:00",
            "coverage": {
                "complete": True,
                "required_count": 1,
                "covered_count": 1,
                "missing_symbols": [],
            },
            "positions": [
                {
                    "thscode": "000001.SZ",
                    "quantity": 100,
                    "accounts": [
                        {
                            "account_id": "cash",
                            "account_type": "cash",
                            "as_of": "2026-08-28",
                            "quantity": 100,
                        }
                    ],
                    "price": 12.0,
                    "last_close": 11.5,
                    "quote_at": "2026-09-01T14:57:15+08:00",
                    "quote_verified": True,
                }
            ],
        }
        self.assertTrue(
            dashboard._intraday_point_matches_portfolio(point, portfolio, configured)
        )
        quantity_tampered = copy.deepcopy(point)
        quantity_tampered["positions"][0]["quantity"] = 99
        self.assertFalse(
            dashboard._intraday_point_matches_portfolio(
                quantity_tampered, portfolio, configured
            )
        )
        time_tampered = copy.deepcopy(point)
        time_tampered["positions"][0]["quote_at"] = "2026-09-01T16:14:00+08:00"
        self.assertFalse(
            dashboard._intraday_point_matches_portfolio(
                time_tampered, portfolio, configured
            )
        )

    def test_forced_decision_path_cannot_bypass_closed_quote_gate(self) -> None:
        self._seed_quotes()
        captured_quotes: list[dict] = []

        def build_decision(*, force: bool = False) -> dict:
            captured_quotes.append(dashboard.get_quotes_payload(force=force))
            return {
                "ok": True,
                "decision_ready": False,
                "snapshot_id": "closed-cache-decision",
                "as_of": {},
                "data_quality": {},
            }

        with (
            patch.object(
                dashboard,
                "_background_refresh_profile",
                return_value=self.CLOSED_PROFILE,
            ),
            patch.object(
                dashboard,
                "_refresh_portfolio_config_if_changed",
                return_value=False,
            ),
            patch.object(dashboard, "PORTFOLIO_MTIME_NS", OLD_MTIME),
            patch.object(dashboard, "_attach_position_advice", side_effect=lambda payload: payload),
            patch.object(dashboard, "_build_decision_context", side_effect=build_decision),
            patch.object(
                dashboard,
                "_build_quotes_payload",
                side_effect=AssertionError("forced decision must not fetch closed quotes"),
            ) as quote_build,
            patch.object(dashboard.threading, "Thread") as thread,
        ):
            result = dashboard.get_decision_context(force=True)

        quote_build.assert_not_called()
        thread.assert_not_called()
        self.assertEqual("closed-cache-decision", result["snapshot_id"])
        self.assertEqual(NOW_ISO, captured_quotes[0]["market_status"]["quote_time"])


class DashboardBackgroundRefreshTests(unittest.TestCase):
    def test_refresh_profile_distinguishes_session_phases(self) -> None:
        cases = {
            "2026-08-31T09:00:00+08:00": ("pre_open", 30.0, 600.0, False),
            "2026-08-31T09:20:00+08:00": ("auction", 3.0, 600.0, True),
            "2026-08-31T09:25:00+08:00": ("pre_open", 30.0, 600.0, False),
            "2026-08-31T09:29:59+08:00": ("pre_open", 30.0, 600.0, False),
            "2026-08-31T09:30:00+08:00": ("open", 3.0, 600.0, True),
            "2026-08-31T10:00:00+08:00": ("open", 3.0, 600.0, True),
            "2026-08-31T12:00:00+08:00": ("lunch", 30.0, 600.0, False),
            "2026-08-31T16:00:00+08:00": ("post_close", 300.0, 900.0, False),
            "2026-08-31T22:00:00+08:00": ("overnight", 900.0, 1800.0, False),
            "2026-09-05T10:00:00+08:00": ("weekend", 900.0, 3600.0, False),
            "2026-10-01T10:00:00+08:00": ("holiday", 900.0, 3600.0, False),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                profile = dashboard._background_refresh_profile(datetime.fromisoformat(value))
                self.assertEqual(expected[0], profile["phase"])
                self.assertEqual(expected[1], profile["quote_seconds"])
                self.assertEqual(expected[2], profile["position_news_seconds"])
                self.assertEqual(expected[3], profile["quote_refresh_enabled"])
                self.assertEqual(120.0, profile["market_news_seconds"])
                self.assertIn("daily_snapshot_seconds", profile)
                self.assertEqual(21600.0, profile["macro_snapshot_seconds"])
                self.assertEqual(3600.0, profile["data_retention_seconds"])
                self.assertIn("decision_seconds", profile)
                self.assertIn("tomorrow_plans_seconds", profile)
                self.assertEqual(1800.0, profile["tomorrow_plans_seconds"])
                self.assertIn("index_charts_seconds", profile)
                self.assertEqual(900.0, profile["index_charts_seconds"])

    def test_calendar_fallback_does_not_crash_on_an_unsupported_future_year(self) -> None:
        observed = datetime.fromisoformat("2027-01-04T10:00:00+08:00")
        with patch.object(
            dashboard,
            "_china_is_holiday",
            side_effect=NotImplementedError("future year not bundled"),
        ):
            profile = dashboard._background_refresh_profile(observed)

        self.assertEqual("open", profile["phase"])
        self.assertTrue(profile["quote_refresh_enabled"])
        self.assertEqual("weekday_fallback_unsupported_year", profile["calendar_status"])

    def test_market_status_is_closed_on_a_weekday_public_holiday(self) -> None:
        observed = datetime.fromisoformat("2026-10-01T10:00:00+08:00")
        freshest = datetime.fromisoformat("2026-09-30T15:00:00+08:00")
        with patch.object(dashboard, "_now", return_value=observed):
            status = dashboard._market_status(freshest)

        self.assertEqual("closed", status["state"])
        self.assertFalse(status["trading_day"])
        self.assertEqual("public_holiday", status["calendar_status"])
        self.assertIn("法定休市", status["label"])

    def test_scheduler_refreshes_all_feeds_without_browser_requests_and_stops(self) -> None:
        profile = {
            "phase": "open",
            "quote_seconds": 60.0,
            "position_news_seconds": 60.0,
            "market_news_seconds": 60.0,
            "daily_snapshot_seconds": 60.0,
            "macro_snapshot_seconds": 60.0,
            "data_retention_seconds": 60.0,
            "decision_seconds": 60.0,
            "tomorrow_plans_seconds": 60.0,
            "index_charts_seconds": 60.0,
        }
        service = dashboard.BackgroundRefreshService()
        quote = unittest.mock.Mock(return_value=True)
        position_news = unittest.mock.Mock(return_value=True)
        market_news = unittest.mock.Mock(return_value=True)
        daily_snapshot = unittest.mock.Mock(return_value=True)
        macro_snapshot = unittest.mock.Mock(return_value=True)
        data_retention = unittest.mock.Mock(return_value=True)
        decision = unittest.mock.Mock(return_value=True)
        tomorrow_plans = unittest.mock.Mock(return_value=True)
        index_charts = unittest.mock.Mock(return_value=True)
        paper_t = unittest.mock.Mock(return_value=None)
        autopilot = unittest.mock.Mock(return_value=None)
        overnight = unittest.mock.Mock(return_value=True)
        overnight_correlation = unittest.mock.Mock(return_value=True)
        with (
            patch.object(dashboard, "_background_refresh_profile", return_value=profile),
            patch.object(dashboard, "ensure_quote_refresh", quote),
            patch.object(dashboard, "ensure_news_refresh", position_news),
            patch.object(dashboard, "ensure_market_news_refresh", market_news),
            patch.object(dashboard, "ensure_daily_snapshot_refresh", daily_snapshot),
            patch.object(dashboard, "ensure_macro_snapshot_refresh", macro_snapshot),
            patch.object(dashboard, "ensure_data_retention_refresh", data_retention),
            patch.object(dashboard, "ensure_decision_refresh", decision),
            patch.object(dashboard, "ensure_tomorrow_plans_refresh", tomorrow_plans),
            patch.object(dashboard, "ensure_index_charts_refresh", index_charts),
            patch.object(dashboard.auto_paper_module, "run_all_strategies", paper_t),
            patch.object(dashboard.auto_pilot_module, "run_cycle", autopilot),
            patch.object(dashboard, "ensure_overnight_refresh", overnight),
            patch.object(dashboard, "ensure_overnight_correlation_refresh", overnight_correlation),
        ):
            self.assertTrue(service.start(immediate=True))
            deadline = time.monotonic() + 1.0
            while min(
                quote.call_count,
                position_news.call_count,
                market_news.call_count,
                daily_snapshot.call_count,
                macro_snapshot.call_count,
                data_retention.call_count,
                decision.call_count,
                tomorrow_plans.call_count,
                index_charts.call_count,
                paper_t.call_count,
                autopilot.call_count,
                overnight.call_count,
                overnight_correlation.call_count,
            ) == 0:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
            with service._state_lock:
                thread = service._thread
            self.assertIsNotNone(thread)
            self.assertFalse(thread.daemon)
            self.assertTrue(service.stop(timeout=1.0))

        quote.assert_called_once_with()
        position_news.assert_called_once_with()
        market_news.assert_called_once_with()
        daily_snapshot.assert_called_once_with()
        macro_snapshot.assert_called_once_with()
        data_retention.assert_called_once_with()
        decision.assert_called_once_with()
        tomorrow_plans.assert_called_once_with()
        index_charts.assert_called_once_with()
        paper_t.assert_called_once_with()
        autopilot.assert_called_once_with()
        overnight.assert_called_once_with()
        overnight_correlation.assert_called_once_with()
        self.assertFalse(service.snapshot()["running"])

    def test_scheduler_runs_retention_immediately_on_normal_start(self) -> None:
        profile = {
            "phase": "overnight",
            "quote_seconds": 900.0,
            "position_news_seconds": 1800.0,
            "market_news_seconds": 120.0,
            "daily_snapshot_seconds": 1800.0,
            "macro_snapshot_seconds": 21600.0,
            "data_retention_seconds": 3600.0,
            "decision_seconds": 900.0,
            "tomorrow_plans_seconds": 1800.0,
            "index_charts_seconds": 900.0,
        }
        service = dashboard.BackgroundRefreshService()
        with (
            patch.object(dashboard, "_background_refresh_profile", return_value=profile),
            patch.object(dashboard.time, "monotonic", return_value=100.0),
            patch.object(dashboard.threading, "Thread") as thread_class,
        ):
            self.assertTrue(service.start(immediate=False))

        thread_class.return_value.start.assert_called_once_with()
        with service._state_lock:
            self.assertEqual(100.0, service._next_due["data_retention"])
            self.assertEqual(100.0, service._next_due["tomorrow_plans"])
            self.assertEqual(100.0, service._next_due["index_charts"])
            self.assertEqual(1000.0, service._next_due["quote"])
            self.assertEqual(1900.0, service._next_due["position_news"])

    def test_scheduler_recovers_after_run_due_raises_without_deadlocking(self) -> None:
        service = dashboard.BackgroundRefreshService()
        calls = 0

        def flaky_run_due() -> float:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("temporary scheduler failure")
            service._stop_event.set()
            return 0.05

        with (
            patch.object(service, "run_due", side_effect=flaky_run_due),
            patch.object(service._stop_event, "wait", return_value=False),
        ):
            worker = threading.Thread(target=service._run, daemon=True)
            worker.start()
            worker.join(timeout=0.5)

        self.assertFalse(worker.is_alive(), "scheduler deadlocked while recording its error")
        self.assertEqual(2, calls)
        self.assertIn("RuntimeError", service.snapshot()["last_errors"]["scheduler"])

    def test_recent_retention_state_does_not_skip_an_oversize_advice_ledger(self) -> None:
        policy = {
            "cleanup_interval_seconds": 3600,
            "position_advice_audit": {
                "max_bytes": 64 * 1024,
                "keep_recent_transitions": 3,
            },
        }
        observed = datetime.fromisoformat("2026-09-01T12:00:00+08:00")
        with tempfile.TemporaryDirectory() as temporary:
            audit_path = Path(temporary) / "position-advice-audit.jsonl"
            audit_path.write_bytes(b"x" * (64 * 1024 + 1))
            with (
                patch.object(dashboard, "POSITION_ADVICE_AUDIT_PATH", audit_path),
                patch.object(dashboard, "load_retention_policy", return_value=policy),
                patch.object(
                    dashboard,
                    "_read_json",
                    return_value={"completed_at": "2026-09-01T11:59:00+08:00"},
                ),
                patch.object(dashboard, "_now", return_value=observed),
                patch.object(dashboard, "_spawn_maintenance", return_value=True) as spawn,
            ):
                self.assertTrue(dashboard.ensure_data_retention_refresh())

        self.assertEqual("data_retention", spawn.call_args.args[0])

    def test_forward_validation_waits_for_same_day_completed_snapshot(self) -> None:
        with (
            patch.object(
                dashboard,
                "_now",
                return_value=datetime.fromisoformat("2026-08-31T14:59:00+08:00"),
            ),
            patch.object(dashboard, "_spawn_maintenance") as spawn,
        ):
            self.assertFalse(dashboard.ensure_forward_validation_refresh())
        spawn.assert_not_called()

        context = {"snapshot_id": "snapshot-1", "opportunities": {}}
        with (
            patch.object(
                dashboard,
                "_now",
                return_value=datetime.fromisoformat("2026-08-31T16:00:00+08:00"),
            ),
            patch.object(
                dashboard,
                "_read_json",
                return_value={
                    "data_date": "2026-08-31",
                    "validation": {"passed": True},
                },
            ),
            patch.object(dashboard, "_spawn_maintenance", return_value=True) as spawn,
        ):
            self.assertTrue(
                dashboard.ensure_forward_validation_refresh(context=context)
            )
        self.assertEqual("forward_validation", spawn.call_args.args[0])

        with (
            patch.object(
                dashboard,
                "_now",
                return_value=datetime.fromisoformat("2026-08-31T16:00:00+08:00"),
            ),
            patch.object(
                dashboard,
                "_read_json",
                return_value={
                    "data_date": "2026-08-28",
                    "validation": {"passed": True},
                },
            ),
            patch.object(dashboard, "_spawn_maintenance") as spawn,
        ):
            self.assertFalse(dashboard.ensure_forward_validation_refresh())
        spawn.assert_not_called()

    def test_decision_refresh_hands_bound_context_to_forward_validation(self) -> None:
        context = {"snapshot_id": "snapshot-1", "opportunities": {"radar_id": "r1"}}

        def run_worker(name, worker):
            self.assertEqual("decision", name)
            worker()
            return True

        with (
            patch.object(dashboard, "get_decision_context", return_value=context),
            patch.object(
                dashboard, "ensure_forward_validation_refresh", return_value=True
            ) as forward,
            patch.object(dashboard, "_spawn_maintenance", side_effect=run_worker),
        ):
            self.assertTrue(dashboard.ensure_decision_refresh())

        forward.assert_called_once_with(context=context)

    def test_entering_open_session_shortens_overnight_deadline(self) -> None:
        service = dashboard.BackgroundRefreshService()
        with service._state_lock:
            service._next_due = {
                "quote": 1_000.0,
                "position_news": 2_000.0,
                "market_news": 500.0,
                "daily_snapshot": 2_000.0,
                "macro_snapshot": 2_000.0,
                "data_retention": 2_000.0,
                "decision": 2_000.0,
                "tomorrow_plans": 2_000.0,
                "index_charts": 2_000.0,
                "paper_t": 2_000.0,
                "autopilot": 2_000.0,
                "overnight": 2_000.0,
                "overnight_correlation": 2_000.0,
            }
            service._intervals = {
                "quote": 900.0,
                "position_news": 1800.0,
                "market_news": 120.0,
                "daily_snapshot": 3600.0,
                "macro_snapshot": 21600.0,
                "data_retention": 3600.0,
                "decision": 900.0,
                "tomorrow_plans": 1800.0,
                "index_charts": 900.0,
                "paper_t": 1800.0,
                "autopilot": 1800.0,
                "overnight": 1800.0,
                "overnight_correlation": 1800.0,
            }
        profile = {
            "phase": "open",
            "quote_seconds": 3.0,
            "position_news_seconds": 600.0,
            "market_news_seconds": 120.0,
            "daily_snapshot_seconds": 3600.0,
            "macro_snapshot_seconds": 21600.0,
            "data_retention_seconds": 3600.0,
            "decision_seconds": 30.0,
            "tomorrow_plans_seconds": 1800.0,
            "index_charts_seconds": 900.0,
        }
        with (
            patch.object(dashboard, "_background_refresh_profile", return_value=profile),
            patch.object(dashboard, "ensure_quote_refresh") as quote,
            patch.object(dashboard, "ensure_news_refresh") as news,
            patch.object(dashboard, "ensure_market_news_refresh") as market_news,
            patch.object(dashboard, "ensure_daily_snapshot_refresh") as daily_snapshot,
            patch.object(dashboard, "ensure_macro_snapshot_refresh") as macro_snapshot,
            patch.object(dashboard, "ensure_data_retention_refresh") as data_retention,
            patch.object(dashboard, "ensure_decision_refresh") as decision,
            patch.object(dashboard, "ensure_tomorrow_plans_refresh") as tomorrow_plans,
            patch.object(dashboard, "ensure_index_charts_refresh") as index_charts,
        ):
            delay = service.run_due(now_monotonic=100.0)

        self.assertEqual(3.0, delay)
        with service._state_lock:
            self.assertEqual(103.0, service._next_due["quote"])
            self.assertEqual(700.0, service._next_due["position_news"])
        quote.assert_not_called()
        news.assert_not_called()
        market_news.assert_not_called()
        daily_snapshot.assert_not_called()
        macro_snapshot.assert_not_called()
        data_retention.assert_not_called()
        decision.assert_not_called()
        tomorrow_plans.assert_not_called()
        index_charts.assert_not_called()

    def test_daily_snapshot_refresh_is_deferred_during_partial_bar_window(self) -> None:
        with (
            patch.object(
                dashboard,
                "_background_refresh_profile",
                return_value={"phase": "open"},
            ),
            patch.object(dashboard, "_spawn_maintenance") as spawn,
        ):
            started = dashboard.ensure_daily_snapshot_refresh()

        self.assertFalse(started)
        spawn.assert_not_called()
        self.assertIn(
            "partial",
            dashboard.MAINTENANCE_STATE["daily_snapshot"]["last_skip_reason"],
        )

    def test_daily_snapshot_refresh_skips_matching_closed_quote_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "daily.json"
            snapshot.write_text(
                json.dumps(
                    {
                        "data_date": "2026-08-31",
                        "validation": {"passed": True},
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.object(dashboard, "MARKET_SNAPSHOT_PATH", snapshot),
                patch.object(
                    dashboard,
                    "_background_refresh_profile",
                    return_value={"phase": "post_close"},
                ),
                patch.object(
                    dashboard,
                    "_cached_quote_session",
                    return_value=("closed", "2026-08-31"),
                ),
                patch.object(dashboard, "_spawn_maintenance") as spawn,
            ):
                started = dashboard.ensure_daily_snapshot_refresh()

        self.assertFalse(started)
        spawn.assert_not_called()
        self.assertIn(
            "already current",
            dashboard.MAINTENANCE_STATE["daily_snapshot"]["last_skip_reason"],
        )

    def test_daily_snapshot_refresh_starts_when_closed_session_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "daily.json"
            snapshot.write_text(
                json.dumps(
                    {
                        "data_date": "2026-08-28",
                        "validation": {"passed": True},
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.object(dashboard, "MARKET_SNAPSHOT_PATH", snapshot),
                patch.object(
                    dashboard,
                    "_background_refresh_profile",
                    return_value={"phase": "post_close"},
                ),
                patch.object(
                    dashboard,
                    "_cached_quote_session",
                    return_value=("closed", "2026-08-31"),
                ),
                patch.object(
                    dashboard, "_spawn_maintenance", return_value=True
                ) as spawn,
            ):
                started = dashboard.ensure_daily_snapshot_refresh()

        self.assertTrue(started)
        spawn.assert_called_once()
        self.assertEqual("daily_snapshot", spawn.call_args.args[0])


class DashboardEastmoneyCircuitTests(unittest.TestCase):
    def setUp(self) -> None:
        with dashboard.EM_THROTTLE_LOCK:
            self.saved_last_call = dashboard.EM_LAST_CALL
            self.saved_circuits = copy.deepcopy(dashboard.EM_CIRCUITS)
            dashboard.EM_LAST_CALL = 0.0
            dashboard.EM_CIRCUITS.clear()

    def tearDown(self) -> None:
        with dashboard.EM_THROTTLE_LOCK:
            dashboard.EM_LAST_CALL = self.saved_last_call
            dashboard.EM_CIRCUITS.clear()
            dashboard.EM_CIRCUITS.update(self.saved_circuits)

    @staticmethod
    def _response(status_code: int, retry_after: str = ""):
        response = unittest.mock.Mock()
        response.status_code = status_code
        response.headers = {"Retry-After": retry_after} if retry_after else {}
        return response

    def test_403_and_429_open_host_circuit_and_suppress_repeated_io(self) -> None:
        self.assertFalse(
            dashboard.EM_RETRY.is_retry("GET", 429, has_retry_after=True),
            "urllib3 must hand the first 429 to the application circuit breaker",
        )
        for status_code in (403, 429):
            with self.subTest(status_code=status_code):
                with dashboard.EM_THROTTLE_LOCK:
                    dashboard.EM_LAST_CALL = 0.0
                    dashboard.EM_CIRCUITS.clear()
                response = self._response(status_code)
                with (
                    patch.object(dashboard.time, "monotonic", side_effect=[100.0, 100.1, 100.2]),
                    patch.object(dashboard.EM_SESSION, "get", return_value=response) as get,
                ):
                    self.assertIs(
                        response,
                        dashboard._serialized_eastmoney_get(dashboard.EASTMONEY_SEARCH),
                    )
                    with self.assertRaisesRegex(
                        dashboard.EastmoneyCircuitOpen, f"HTTP {status_code}"
                    ):
                        dashboard._serialized_eastmoney_get(dashboard.EASTMONEY_SEARCH)
                get.assert_called_once()
                circuit = dashboard.EM_CIRCUITS["search-api-web.eastmoney.com"]
                self.assertEqual(status_code, circuit["status_code"])
                self.assertEqual(1900.1, circuit["open_until_monotonic"])

    def test_circuit_is_per_host_while_serial_lock_is_process_wide(self) -> None:
        blocked = self._response(429)
        healthy = self._response(200)
        with (
            patch.object(
                dashboard.time,
                "monotonic",
                side_effect=[100.0, 100.1, 100.2, 100.3],
            ),
            patch.object(dashboard.time, "sleep") as sleep,
            patch.object(dashboard.EM_SESSION, "get", side_effect=[blocked, healthy]) as get,
        ):
            dashboard._serialized_eastmoney_get(dashboard.EASTMONEY_SEARCH)
            self.assertIs(
                healthy,
                dashboard._serialized_eastmoney_get(
                    dashboard.market_news_module.EASTMONEY_URL
                ),
            )

        self.assertEqual(2, get.call_count)
        sleep.assert_called_once()
        self.assertIn("search-api-web.eastmoney.com", dashboard.EM_CIRCUITS)
        self.assertNotIn("np-weblist.eastmoney.com", dashboard.EM_CIRCUITS)

    def test_success_after_cooldown_closes_circuit(self) -> None:
        hostname = "search-api-web.eastmoney.com"
        dashboard.EM_CIRCUITS[hostname] = {
            "status_code": 403,
            "open_until_monotonic": 99.0,
            "opened_at": NOW_ISO,
        }
        response = self._response(200)
        with (
            patch.object(dashboard.time, "monotonic", side_effect=[100.0, 100.1]),
            patch.object(dashboard.EM_SESSION, "get", return_value=response),
        ):
            dashboard._serialized_eastmoney_get(dashboard.EASTMONEY_SEARCH)
        self.assertNotIn(hostname, dashboard.EM_CIRCUITS)


class DashboardAtomicCacheTests(unittest.TestCase):
    def test_failed_replace_keeps_previous_cache_and_removes_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            path.write_text('{"version":"old"}\n', encoding="utf-8")
            with patch.object(dashboard.os, "replace", side_effect=OSError("disk error")):
                with self.assertRaisesRegex(OSError, "disk error"):
                    dashboard._atomic_write_json(path, {"version": "new"})

            self.assertEqual('{"version":"old"}\n', path.read_text(encoding="utf-8"))
            self.assertEqual([], list(Path(directory).glob(".cache.json.*.tmp")))


def _position_block_portfolio() -> tuple[dict, list]:
    portfolio = {
        "portfolio_id": "b01-test",
        "as_of": "2026-09-01",
        "accounts": [
            {
                "account_id": "cash",
                "account_type": "cash",
                "cash": 0.0,
                "debt": 0.0,
                "positions": [],
            }
        ],
    }
    positions = [
        {
            "account_id": "cash",
            "account_type": "cash",
            "thscode": "000001.SZ",
            "symbol": "sz000001",
            "code": "000001",
            "name": "A",
            "instrument_type": "stock",
            "quantity": 100,
        },
        {
            "account_id": "cash",
            "account_type": "cash",
            "thscode": "600000.SH",
            "symbol": "sh600000",
            "code": "600000",
            "name": "B",
            "instrument_type": "stock",
            "quantity": 100,
        },
    ]
    return portfolio, positions


class PortfolioDailyPnlCompletenessTests(unittest.TestCase):
    """B01: a partial day P&L must never impersonate the full total."""

    def _build(self, quotes):
        portfolio, positions = _position_block_portfolio()
        errors: list[str] = []
        rows, summary = dashboard._build_portfolio_position_block(
            portfolio,
            positions,
            quotes=quotes,
            official_quotes={},
            official_provider={},
            live_window=False,
            errors=errors,
        )
        return rows, summary

    def test_partial_coverage_returns_null_total_with_covered_amount(self) -> None:
        quotes = {
            "sz000001": {
                "price": 11.0,
                "prev_close": 10.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
            # B has no quote -> snapshot fallback with prev_close None.
        }
        rows, summary = self._build(quotes)

        self.assertIsNone(summary["daily_pnl"])
        self.assertEqual(1, summary["daily_pnl_coverage_count"])
        self.assertEqual(100.0, summary["covered_daily_pnl_cny"])
        self.assertEqual(2, summary["position_count"])
        self.assertEqual(1, summary["quote_coverage_count"])
        self.assertIsNone(summary["accounts"][0]["daily_pnl"])

    def test_full_coverage_returns_total(self) -> None:
        quotes = {
            "sz000001": {
                "price": 11.0,
                "prev_close": 10.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
            "sh600000": {
                "price": 21.0,
                "prev_close": 20.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
        }
        rows, summary = self._build(quotes)

        self.assertEqual(200.0, summary["daily_pnl"])
        self.assertEqual(2, summary["daily_pnl_coverage_count"])
        self.assertEqual(200.0, summary["covered_daily_pnl_cny"])
        self.assertEqual(200.0, summary["accounts"][0]["daily_pnl"])

    def test_true_zero_total_is_preserved(self) -> None:
        quotes = {
            "sz000001": {
                "price": 10.0,
                "prev_close": 10.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
            "sh600000": {
                "price": 20.0,
                "prev_close": 20.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
        }
        rows, summary = self._build(quotes)

        self.assertEqual(0.0, summary["daily_pnl"])
        self.assertEqual(0.0, summary["covered_daily_pnl_cny"])
        self.assertEqual(2, summary["daily_pnl_coverage_count"])

    def test_all_rows_missing_returns_null_covered_amount(self) -> None:
        rows, summary = self._build({})

        self.assertIsNone(summary["daily_pnl"])
        self.assertIsNone(summary["covered_daily_pnl_cny"])
        self.assertEqual(0, summary["daily_pnl_coverage_count"])


class CachedQuotesRecomputeTests(unittest.TestCase):
    """B02: reading a cache must re-derive coverage and totals from row state."""

    def _cached_payload(self) -> dict:
        portfolio, positions = _position_block_portfolio()
        quotes = {
            "sz000001": {
                "price": 11.0,
                "prev_close": 10.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
            "sh600000": {
                "price": 21.0,
                "prev_close": 20.0,
                "quote_time_raw": "20260901100000",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
        }
        rows, summary = dashboard._build_portfolio_position_block(
            portfolio,
            positions,
            quotes=quotes,
            official_quotes={},
            official_provider={},
            live_window=False,
            errors=[],
        )
        return {
            "ok": True,
            "generated_at": "2026-09-01T10:00:00+08:00",
            "market_status": {
                "state": "open",
                "quote_time": "2026-09-01T10:00:00+08:00",
            },
            "portfolio": {**summary, "config_mtime_ns": 1},
            "portfolios": [
                {
                    "portfolio_id": "main",
                    "label": "主组合",
                    "daily_pnl": summary["daily_pnl"],
                    "market_value": summary["market_value"],
                    "net_equity": summary["net_equity"],
                }
            ],
            "portfolio_views": {},
            "positions": rows,
            "watchlist": [],
            "errors": [],
        }

    def test_stale_rows_drop_out_of_summary_at_read_time(self) -> None:
        cached = self._cached_payload()
        original = copy.deepcopy(cached)
        # Simulate the live window having moved past the cached quote times.
        later = datetime.fromisoformat("2026-09-01T10:05:00+08:00")
        with patch.object(dashboard, "_now", return_value=later):
            served = dashboard._cached_quotes_payload(cached, age=30.0, last_error="", refreshing=False)

        self.assertTrue(served["positions"][0]["is_stale"])
        self.assertTrue(served["positions"][1]["is_stale"])
        self.assertIsNone(served["portfolio"]["daily_pnl"])
        self.assertIsNone(served["portfolio"]["covered_daily_pnl_cny"])
        self.assertEqual(0, served["portfolio"]["daily_pnl_coverage_count"])
        self.assertEqual(0, served["portfolio"]["quote_coverage_count"])
        self.assertIsNone(served["portfolio"]["accounts"][0]["daily_pnl"])
        # The original capture is not mutated in place.
        self.assertEqual(original, cached)

    def test_fresh_rows_keep_their_summary(self) -> None:
        cached = self._cached_payload()
        same_time = datetime.fromisoformat("2026-09-01T10:00:30+08:00")
        with patch.object(dashboard, "_now", return_value=same_time):
            served = dashboard._cached_quotes_payload(cached, age=1.0, last_error="", refreshing=False)

        self.assertEqual(200.0, served["portfolio"]["daily_pnl"])
        self.assertEqual(2, served["portfolio"]["daily_pnl_coverage_count"])
        self.assertEqual(2, served["portfolio"]["quote_coverage_count"])


class WriteRequestSecurityTests(unittest.TestCase):
    def _handler(self, path: str, body: bytes = b"", **headers: str):
        handler = object.__new__(dashboard.DashboardHandler)
        handler.path = path
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {
            "Host": "127.0.0.1:8765",
            "Content-Length": str(len(body)),
            **headers,
        }
        handler.rfile = io.BytesIO(body)
        captured = []

        def capture(payload, status=200):
            captured.append((int(status), copy.deepcopy(payload)))

        handler._send_json = capture
        return handler, captured

    def test_cross_site_void_is_rejected_before_business_logic(self) -> None:
        handler, captured = self._handler(
            "/api/paper-t/void",
            b'{"strategy":"agg-reverse","reason":"x"}',
            Origin="https://evil.example",
            **{"Content-Type": "text/plain"},
        )
        with patch.object(dashboard.auto_paper_module, "void_session") as void:
            handler.do_POST()
        self.assertEqual(403, captured[0][0])
        void.assert_not_called()

    def test_text_plain_json_cannot_bypass_content_type_gate(self) -> None:
        handler, captured = self._handler(
            "/api/paper-t/void",
            b'{"strategy":"agg-reverse","reason":"x"}',
            **{"Content-Type": "text/plain"},
        )
        with patch.object(dashboard.auto_paper_module, "void_session") as void:
            handler.do_POST()
        self.assertEqual(415, captured[0][0])
        void.assert_not_called()

    def test_same_origin_json_write_still_works(self) -> None:
        handler, captured = self._handler(
            "/api/portfolios",
            b'{"label":"same-origin"}',
            Origin="http://127.0.0.1:8765",
            **{"Sec-Fetch-Site": "same-origin", "Content-Type": "application/json; charset=utf-8"},
        )
        with patch.object(
            dashboard,
            "create_user_portfolio",
            return_value={"ok": True, "created": "pf-test"},
        ) as create:
            handler.do_POST()
        self.assertEqual(201, captured[0][0])
        create.assert_called_once_with({"label": "same-origin"})

    def test_loopback_json_client_without_browser_headers_still_works(self) -> None:
        handler, captured = self._handler(
            "/api/portfolios",
            b'{"label":"cli"}',
            **{"Content-Type": "application/json"},
        )
        with patch.object(
            dashboard,
            "create_user_portfolio",
            return_value={"ok": True, "created": "pf-cli"},
        ) as create:
            handler.do_POST()
        self.assertEqual(201, captured[0][0])
        create.assert_called_once_with({"label": "cli"})

    def test_cross_site_delete_is_rejected_before_business_logic(self) -> None:
        handler, captured = self._handler(
            "/api/portfolios/pf-test",
            Origin="https://evil.example",
            **{"Sec-Fetch-Site": "cross-site"},
        )
        with patch.object(dashboard, "delete_user_portfolio") as delete:
            handler.do_DELETE()
        self.assertEqual(403, captured[0][0])
        delete.assert_not_called()


class HeadRequestLoopbackTests(unittest.TestCase):
    """B05: HEAD must pass the same loopback gate as GET."""

    def _handler(self, host: str):
        handler = object.__new__(dashboard.DashboardHandler)
        handler.path = "/index.html"
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {"Host": host}
        return handler

    def test_head_is_overridden_on_the_handler(self) -> None:
        self.assertIn("do_HEAD", dashboard.DashboardHandler.__dict__)

    def test_foreign_host_head_is_rejected_before_static_handler(self) -> None:
        handler = self._handler("evil.example.com:8765")
        statuses: list[int] = []
        handler.send_response = lambda status: statuses.append(int(status))
        handler.send_header = lambda _name, _value: None
        handler._security_headers = lambda: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        handler.do_HEAD()

        self.assertEqual([403], statuses)
        self.assertEqual(b"", handler.wfile.getvalue())

    def test_loopback_head_reaches_the_static_handler(self) -> None:
        handler = self._handler("127.0.0.1:8765")
        called = []
        handler.send_response = lambda status: called.append(int(status))
        handler.send_header = lambda _name, _value: None
        handler._security_headers = lambda: None
        handler.end_headers = lambda: None
        handler.wfile = io.BytesIO()

        class _Base:
            @staticmethod
            def do_HEAD(self=None):
                called.append("static")

        with patch.object(
            dashboard.SimpleHTTPRequestHandler, "do_HEAD", _Base.do_HEAD
        ):
            handler.do_HEAD()

        self.assertIn("static", called)


if __name__ == "__main__":
    unittest.main()


class HoldingFundamentalsRouteTests(unittest.TestCase):
    """GET /api/holding-fundamentals：loopback 门禁、组合解析与失败语义。"""

    def _handler(self, path: str, client: str = "127.0.0.1", host: str = "127.0.0.1:8765"):
        handler = object.__new__(dashboard.DashboardHandler)
        handler.path = path
        handler.client_address = (client, 12345)
        handler.headers = {"Host": host}
        captured = []

        def capture(payload, status=200):
            captured.append((int(status), copy.deepcopy(payload)))

        handler._send_json = capture
        return handler, captured

    def test_route_is_registered_on_get(self) -> None:
        source = Path(dashboard.__file__).read_text(encoding="utf-8")
        self.assertIn('parsed.path == "/api/holding-fundamentals"', source)

    def test_non_loopback_client_is_rejected(self) -> None:
        handler, captured = self._handler("/api/holding-fundamentals", client="10.0.0.7")
        with patch.object(dashboard.holding_fundamentals_module, "get_holding_fundamentals") as get:
            handler.do_GET()
        self.assertEqual(403, captured[0][0])
        get.assert_not_called()

    def test_successful_payload_is_returned_with_portfolio_id(self) -> None:
        handler, captured = self._handler("/api/holding-fundamentals")
        entry = {"portfolio_id": "main", "positions": [{"code": "000977", "instrument_type": "stock"}]}
        payload = {"entries": {"000977": {"available": True}}, "stale": False}
        with patch.object(dashboard, "_resolve_portfolio_entry", return_value=entry), \
             patch.object(dashboard.holding_fundamentals_module, "get_holding_fundamentals", return_value=payload) as get:
            handler.do_GET()
        self.assertEqual(200, captured[0][0])
        self.assertTrue(captured[0][1]["ok"])
        self.assertEqual("main", captured[0][1]["portfolio_id"])
        self.assertEqual(payload["entries"], captured[0][1]["entries"])
        get.assert_called_once_with(entry["positions"], force=False)

    def test_force_query_flag_is_forwarded(self) -> None:
        handler, captured = self._handler("/api/holding-fundamentals?refresh=1")
        entry = {"portfolio_id": "main", "positions": []}
        with patch.object(dashboard, "_resolve_portfolio_entry", return_value=entry), \
             patch.object(
                 dashboard.holding_fundamentals_module,
                 "get_holding_fundamentals",
                 return_value={"entries": {}},
             ) as get:
            handler.do_GET()
        self.assertEqual(200, captured[0][0])
        get.assert_called_once_with([], force=True)

    def test_unknown_portfolio_returns_404(self) -> None:
        handler, captured = self._handler("/api/holding-fundamentals?portfolio=pf-missing")
        with patch.object(dashboard, "_resolve_portfolio_entry", return_value=None):
            handler.do_GET()
        self.assertEqual(404, captured[0][0])

    def test_upstream_failure_is_503_not_empty_entries(self) -> None:
        handler, captured = self._handler("/api/holding-fundamentals")
        entry = {"portfolio_id": "main", "positions": [{"code": "000977"}]}
        with patch.object(dashboard, "_resolve_portfolio_entry", return_value=entry), \
             patch.object(
                 dashboard.holding_fundamentals_module,
                 "get_holding_fundamentals",
                 side_effect=RuntimeError("datacenter blocked"),
             ):
            handler.do_GET()
        self.assertEqual(503, captured[0][0])
        self.assertFalse(captured[0][1]["ok"])
        # 失败时不能返回空 entries：否则前端会把接口故障显示成「未披露」。
        self.assertNotIn("entries", captured[0][1])


class PersonalIndexVolumeUnitTests(unittest.TestCase):
    """个人指数当日 bar 的成交量单位必须与历史 kline 对齐。

    2026-10-28：`_personal_index_quote_rows` 把腾讯的「手」又乘了 100，导致当日
    bar 的量级是历史序列的约 100 倍（实测 6.7e13 vs 中位数 5.7e11），成交量副图
    出现一根突出的假巨量柱。
    """

    def test_intraday_volume_is_not_rescaled(self) -> None:
        quotes = {
            "sh600000": {"open": 1.0, "close": 1.0, "high": 1.0, "low": 1.0,
                         "volume_lots": 12345.0, "date": "2026-10-28"},
        }
        with patch.object(dashboard, "_live_quote_ohlcv", return_value=(quotes, "2026-10-28")),              patch.object(dashboard, "PERSONAL_INDEX_HOLDINGS", {"600000": ("测试", 100)}),              patch.object(dashboard, "PERSONAL_INDEX_BENCHMARKS", []):
            rows, trade_date = dashboard._personal_index_quote_rows()
        self.assertEqual(trade_date, "2026-10-28")
        # 腾讯 f6 已是「手」，历史序列同样直接用「手」，不能再乘 100
        self.assertEqual(rows["sh600000"]["volume"], 12345.0)


class IntradayDatesCoverageTests(unittest.TestCase):
    """历史分时回看的日期列表必须包含"台账缺失但本地回补窗口可重建"的交易日。

    2026-12-04 停机（机器关机，launchd 未触发）：台账无该日文件，/dates 便不再
    返回该日，历史分时回看直接从 12-03 跳到 12-07。而回补窗口缓存里存有该日的
    5 分钟数据（GET history 的 backfill_only 路径可以静态重建曲线），因此 /dates
    应把这类"可回补的缺失交易日"并入，前端才能选中并渲染估算曲线。
    """

    @staticmethod
    def _make_cache(root: Path, dates_by_symbol: dict) -> Path:
        symbol_dir = root / "symbols"
        symbol_dir.mkdir(parents=True)
        for name, dates in dates_by_symbol.items():
            document = {
                "schema_version": "intraday-pnl.backfill.symbol-window.v1",
                "thscode": name,
                "bars": {date: {"close": 1.0} for date in dates},
            }
            (symbol_dir / f"{name}.json").write_text(
                json.dumps(document, ensure_ascii=False), encoding="utf-8")
        return root

    def test_covered_dates_union_of_cached_symbol_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._make_cache(Path(tmp), {
                "000977-SZ": ["2026-12-03", "2026-12-04"],
                "600519-SH": ["2026-12-04", "2026-12-07"],
            })
            covered = dashboard._intraday_backfill_covered_dates(cache)
        self.assertEqual(
            ["2026-12-03", "2026-12-04", "2026-12-07"],
            sorted(day.isoformat() for day in covered),
        )

    def test_merge_adds_estimable_missing_days(self) -> None:
        today = date_type(2026, 12, 8)
        ledger = {date_type(2026, 12, day) for day in (1, 2, 3, 7)}
        covered = ledger | {date_type(2026, 12, 4), date_type(2026, 11, 13)}
        all_dates, estimated = dashboard._merge_intraday_pnl_dates(
            ledger, covered, today, 45)
        self.assertIn(date_type(2026, 12, 4), all_dates)
        self.assertEqual([date_type(2026, 11, 13), date_type(2026, 12, 4)], estimated)

    def test_retention_window_caps_estimable_days(self) -> None:
        today = date_type(2026, 12, 8)
        ledger = {date_type(2026, 12, day) for day in (1, 2, 3, 7)}
        covered = ledger | {date_type(2026, 12, 4), date_type(2026, 11, 13)}
        # 保留期 10 天：11-13 在窗口之外，不得出现
        all_dates, estimated = dashboard._merge_intraday_pnl_dates(
            ledger, covered, today, 10)
        self.assertNotIn(date_type(2026, 11, 13), all_dates)
        self.assertEqual([date_type(2026, 12, 4)], estimated)

    def test_today_is_never_estimated(self) -> None:
        today = date_type(2026, 12, 8)
        covered = {date_type(2026, 12, 8), date_type(2026, 12, 4)}
        all_dates, estimated = dashboard._merge_intraday_pnl_dates(set(), covered, today, 45)
        self.assertNotIn(today, all_dates)
        self.assertEqual([date_type(2026, 12, 4)], estimated)

    def test_gap_without_cache_stays_hidden(self) -> None:
        """缓存没有的缺口不得凭空出现（宁缺勿造）。"""
        today = date_type(2026, 12, 8)
        ledger = {date_type(2026, 12, day) for day in (1, 2, 3, 7)}
        covered = ledger  # 缓存未覆盖 12-04
        all_dates, estimated = dashboard._merge_intraday_pnl_dates(
            ledger, covered, today, 45)
        self.assertNotIn(date_type(2026, 12, 4), all_dates)
        self.assertEqual([], estimated)
