"""No real keys, uploads or API access. Run with py -B -m unittest discover code/tests."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import binding_rule, check_claims, validate_capacity
from evaluation.main import billed_nusd, usage_report
from model import Client, Verdict
from policy import maturity, solve
from sources import DATA, Archive, digest, read_csv
from spend import LunaGuard, SpendLimit


class Offline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Archive()
        cls.requests = {
            x["case_id"]: x for x in read_csv(DATA / "marketing_requests.csv")
        }

    def test_backdated_and_future(self):
        r = self.requests["case_62"]
        a = self.archive
        before = digest(a.retrieve(r))
        limits = a.limits["scope_674"]
        current = next(x for x in limits if x["limit_id"] == "ad-limit_138")
        limits.append(dict(current, reported_on="2026-10-08", max_spend_usd=999))
        try:
            self.assertEqual(before, digest(a.retrieve(r)))
        finally:
            limits.pop()

    def test_activation_and_settlement(self):
        for key, balance in [
            ("case_62", 63),
            ("case_82", 15),
            ("case_165", 0),
            ("case_87", 65),
            ("case_189", 0),
        ]:
            case = self.archive.retrieve(self.requests[key])
            self.assertEqual(solve(case, set())["remaining"], balance)
        empty = {"numerator": 0, "denominator": 0}
        self.assertEqual(maturity(empty, "numerator", "2026-12-12"), "unavailable")
        self.assertEqual(
            maturity(dict(empty, denominator=1), "numerator", "2026-12-12"), "confirmed"
        )
        self.assertEqual(
            maturity(dict(empty, settles_on="2026-12-13"), "numerator", "2026-12-12"),
            "pending",
        )

    def test_worst_case(self):
        for key, ad in [("case_642", "ad_191"), ("case_643", None)]:
            result = solve(self.archive.retrieve(self.requests[key]), set())
            if ad is None:
                self.assertEqual(result["allocations"], [])
                self.assertEqual(result["remaining"], 140)
            else:
                self.assertEqual(result["allocations"][0]["ad_variant_id"], ad)
            metric = next(
                x["metric"]
                for x in result["candidates"]
                if x["metric"]["ad_variant_id"] == "ad_191"
            )
            self.assertIsNone(metric["secondary"]["value"])
            self.assertEqual(metric["secondary"]["status"], "pending")

    def test_budget_and_time_independent(self):
        for n, price, time in [
            (50, True, True),
            (88, False, True),
            (138, True, True),
            (426, True, False),
        ]:
            req = self.requests[f"case_{n}"]
            test = solve(self.archive.retrieve(req), set())["tests"][0]
            self.assertEqual(
                (test["fits_budget"], test["fits_deadline"]), (price, time)
            )

    def test_source_caps_and_creative_rules(self):
        samples = {
            r["case_id"]: r for r in read_csv(DATA / "sample_marketing_requests.csv")
        }
        p = self.archive.retrieve(samples["case_01"])
        with self.assertRaises(ValueError):
            validate_capacity(p, "There is $12 remaining capacity.")
        validate_capacity(p, "Stock of 12 units and $55 of signed spend.")
        p = self.archive.retrieve(samples["case_16"])
        self.assertFalse(any(binding_rule(p, b) for b in p["rows"]))
        with self.assertRaises(ValueError):
            check_claims("Creative clearance is withheld.", {})
        b = dict(p["rows"][0], limit={"reason": "The still must show a multipack."})
        self.assertTrue(binding_rule(p, b))
        ledger = solve(p, set())
        self.assertEqual(
            [a["allocation_usd"] for a in ledger["allocations"]], [30, 89, 45]
        )
        self.assertEqual(ledger["remaining"], 36)
        for key, total in [
            ("case_01", 165),
            ("case_12", 125),
            ("case_32", 40),
            ("case_33", 50),
            ("case_34", 0),
            ("case_637", 120),
        ]:
            ledger = solve(self.archive.retrieve(samples[key]), set())
            self.assertEqual(
                sum(a["allocation_usd"] for a in ledger["allocations"]), total
            )
        winners = solve(self.archive.retrieve(samples["case_12"]), set())["candidates"]
        self.assertEqual(
            sorted(
                c["metric"]["primary"]["net_per_spend_usd"]
                for c in winners
                if not c["rejected"]
            ),
            [1.74, 2.59, 4.7, 5.39],
        )

    def test_flex_writes(self):
        usage = {
            "input_tokens": 1000,
            "output_tokens": 200,
            "input_tokens_details": {"cached_tokens": 50, "cache_write_tokens": 900},
        }
        self.assertEqual(billed_nusd("gpt-6-luna", usage, "flex"), 109000)

    def test_usage(self):
        usage = {
            "input_tokens": 12000,
            "output_tokens": 2500,
            "input_tokens_details": {"cached_tokens": 0},
        }
        report = usage_report(
            [{"calls": [{"model": "gpt-6.2-sol", "usage": usage, "seconds": 1}]}] * 500,
            False,
        )
        self.assertIn("USD 24.500000", report)

    def test_persistent_luna_guard(self):
        with TemporaryDirectory() as temp:
            db = Path(temp) / "attempts.sqlite"
            guard = LunaGuard(db, "gpt-6-luna", "0.28")
            ticket = guard.reserve("Answer")
            guard.finish(ticket)
            guard.db.close()
            guard = LunaGuard(db, "gpt-6-luna", "0.28")
            with self.assertRaises(SpendLimit):
                guard.reserve("Verdict")
            guard.finish(ticket, {"input_tokens": 12000, "output_tokens": 2500}, "flex")
            self.assertEqual(
                guard.db.execute("SELECT nusd FROM attempts").fetchone()[0], 1225000
            )
            guard.finish(guard.reserve("Verdict"), status="429")
            guard.db.close()

    def test_luna_configuration(self):
        config = {"OPENAI_MODEL": "gpt-6-luna", "OPENAI_API_KEY": "offline"}
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("model.dotenv_values", return_value=config),
            patch("model.OpenAI"),
            patch("model.LunaGuard"),
        ):
            self.assertEqual(Client(False).model, "gpt-6-luna")

    def test_luna_usage(self):
        # One million tokens in each pricing category, with reads and writes included in input.
        usage = {
            "input_tokens": 3_000_000,
            "output_tokens": 1_000_000,
            "input_tokens_details": {
                "cached_tokens": 1_000_000,
                "cache_write_tokens": 1_000_000,
            },
        }
        report = usage_report(
            [{"calls": [{"model": "gpt-6-luna", "usage": usage, "seconds": 1}]}], False
        )
        self.assertIn("Estimated total USD 0.735000", report)

    def test_mock_isolation_and_retry(self):
        with (
            patch("model.dotenv_values", side_effect=AssertionError("read .env")),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("model.time.sleep"),
        ):
            c = Client(True)
            transport = c.api._client._transport
            original = transport.handler
            calls = []

            def flaky(req):
                calls.append(req.method)
                if len(calls) == 1:
                    return httpx.Response(
                        429, json={"error": {"message": "offline test"}}
                    )
                return original(req)

            transport.handler = flaky
            data = c.ask(
                Verdict, {}, lambda: {"decision": "review", "problems": ["test"]}
            )
            self.assertEqual(data["decision"], "review")
            self.assertEqual(len(c.calls), 2)
            self.assertEqual(c.calls[0]["error"], 429)
            c.api.close()

    def test_fail_closed(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("model.dotenv_values", return_value={}),
            self.assertRaisesRegex(SystemExit, "Missing OPENAI_API_KEY"),
        ):
            Client(False)

    def test_mock_rejects_unknown_approval(self):
        c = Client(True)
        with self.assertRaises(RuntimeError):
            c.ask(Verdict, {}, lambda: {"decision": "fabricated", "problems": []})
        self.assertEqual(len(c.calls), 2)
        c.api.close()


if __name__ == "__main__":
    unittest.main()
