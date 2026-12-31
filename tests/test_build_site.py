import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILD_SITE = ROOT / "build" / "build_site.py"


def valid_quotes():
    return {
        "ok": True,
        "generated_at": "2026-12-31T15:00:00+08:00",
        "portfolio": {"cash": 12345.67, "debt": 890.0, "net_equity": 22000.0},
        "positions": [
            {
                "code": "000001",
                "name": "平安银行",
                "price": 12.0,
                "quantity": 100,
                "available": 100,
                "broker_cost": 10.5,
                "daily_pnl": 150.0,
            }
        ],
    }


def valid_portfolios():
    return {"ok": True, "portfolios": [{"portfolio_id": "main", "label": "主组合"}]}


def export_failure():
    return {
        "ok": False,
        "error_code": "STATIC_EXPORT_FAILED",
        "error": "测试导出失败",
    }


class PublicBuildSiteTests(unittest.TestCase):
    @staticmethod
    def write_snapshot(root: Path, key: str, payload) -> None:
        static_api = root / "static-api"
        static_api.mkdir(parents=True, exist_ok=True)
        (static_api / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    @staticmethod
    def read_snapshot(site: Path, key: str):
        return json.loads((site / "static-api" / f"{key}.json").read_text(encoding="utf-8"))

    def run_build(self, work: Path, *, use_previous: bool = False):
        command = [
            sys.executable,
            str(BUILD_SITE),
            "--source",
            str(ROOT / "dashboard"),
            "--out",
            str(work / "site"),
            "--export-dir",
            str(work / "export"),
            "--full",
        ]
        if use_previous:
            command.extend(["--previous", str(work / "previous")])
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)

    def test_full_portfolio_data_is_published_as_plain_json(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            quotes = valid_quotes()
            portfolios = valid_portfolios()
            decision = {"ok": True, "quotes": quotes, "private_amount_is_intentionally_public": 987.0}
            self.write_snapshot(work / "export", "quotes", quotes)
            self.write_snapshot(work / "export", "portfolios", portfolios)
            self.write_snapshot(work / "export", "decision-context", decision)

            result = self.run_build(work)

            self.assertEqual(0, result.returncode, result.stderr + result.stdout)
            site = work / "site"
            self.assertEqual(quotes, self.read_snapshot(site, "quotes"))
            self.assertEqual(portfolios, self.read_snapshot(site, "portfolios"))
            self.assertEqual(decision, self.read_snapshot(site, "decision-context"))
            self.assertEqual(100, self.read_snapshot(site, "quotes")["positions"][0]["quantity"])
            self.assertEqual(12345.67, self.read_snapshot(site, "quotes")["portfolio"]["cash"])
            self.assertTrue(self.read_snapshot(site, "verify")["public"])
            manifest = self.read_snapshot(site, "manifest")
            self.assertEqual(["decision-context", "portfolios", "quotes"], manifest["keys"])
            self.assertEqual(3, manifest["count"])
            self.assertTrue(manifest["public"])
            self.assertEqual([], list(site.rglob("*.enc")))
            self.assertFalse((site / "crypto-meta.json").exists())
            shim = (site / "static-api-shim.js").read_text(encoding="utf-8")
            self.assertNotIn("asd-static-gate", shim)
            self.assertNotIn("localStorage", shim)
            self.assertNotIn("crypto.subtle", shim)
            self.assertIn('key + ".json"', shim)

    def test_failed_fast_export_reuses_previous_plaintext_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            previous_quotes = valid_quotes()
            previous_portfolios = valid_portfolios()
            previous_breakeven = {"ok": True, "positions": [{"code": "000001", "cost": 10.5}]}
            self.write_snapshot(work / "previous", "quotes", previous_quotes)
            self.write_snapshot(work / "previous", "portfolios", previous_portfolios)
            self.write_snapshot(work / "previous", "breakeven", previous_breakeven)
            self.write_snapshot(work / "export", "quotes", export_failure())
            self.write_snapshot(work / "export", "portfolios", export_failure())

            result = self.run_build(work, use_previous=True)

            self.assertEqual(0, result.returncode, result.stderr + result.stdout)
            site = work / "site"
            self.assertEqual(previous_quotes, self.read_snapshot(site, "quotes"))
            self.assertEqual(previous_portfolios, self.read_snapshot(site, "portfolios"))
            self.assertEqual(previous_breakeven, self.read_snapshot(site, "breakeven"))
            self.assertEqual([], list(site.rglob("*.enc")))

    def test_first_quotes_failure_refuses_to_publish_empty_stock_list(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            self.write_snapshot(work / "export", "quotes", export_failure())
            self.write_snapshot(work / "export", "portfolios", valid_portfolios())

            result = self.run_build(work)

            self.assertNotEqual(0, result.returncode)
            self.assertIn("no positions", result.stderr)

    def test_first_portfolio_registry_failure_refuses_to_publish(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            self.write_snapshot(work / "export", "quotes", valid_quotes())
            self.write_snapshot(work / "export", "portfolios", export_failure())

            result = self.run_build(work)

            self.assertNotEqual(0, result.returncode)
            self.assertIn("portfolio registry is empty", result.stderr)

    def test_retired_encrypted_cache_is_never_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            previous = work / "previous" / "static-api"
            previous.mkdir(parents=True)
            (previous / "quotes.json.enc").write_bytes(b"old-ciphertext")
            (previous / "portfolios.json.enc").write_bytes(b"old-ciphertext")
            self.write_snapshot(work / "export", "quotes", export_failure())
            self.write_snapshot(work / "export", "portfolios", export_failure())

            result = self.run_build(work, use_previous=True)

            self.assertNotEqual(0, result.returncode)
            self.assertEqual([], list((work / "site").rglob("*.enc")))


if __name__ == "__main__":
    unittest.main()
