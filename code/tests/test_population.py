"""Adversarial regressions for defects in previously supported live plans."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import binding_rule
from claims import (
    decision_text,
    validate_inspection,
    validate_writer,
    verify_arithmetic,
    verify_observations,
)
from media import inspect
from policy import solve
from sources import DATA, Archive, read_csv


class PopulationChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Archive()
        cls.requests = {
            r["case_id"]: r for r in read_csv(DATA / "marketing_requests.csv")
        }

    def packet(self, n):
        return self.archive.retrieve(self.requests[f"case_{n}"])

    def test_allocation_and_residual(self):
        for n, amounts, remaining in [(472, [62, 35], 28), (495, [70, 50], 0)]:
            p = self.packet(n)
            result = solve(p, set())
            self.assertEqual(
                [a["allocation_usd"] for a in result["allocations"]], amounts
            )
            statement = decision_text(p["request"], result)
            for a in result["allocations"]:
                self.assertIn(a["scope"]["scope_id"], statement)
            self.assertIn(f"USD {remaining} unallocated", statement)
            with self.assertRaises(ValueError):
                validate_writer(
                    p,
                    result,
                    {
                        "rationale": "Leave $63 unallocated.",
                        "analyzed": [],
                        "creative": [],
                    },
                )

    def test_inspect_presence_not_persistence(self):
        p = self.packet(614)
        b = p["rows"][0]
        rule = binding_rule(p, b)
        with self.assertRaisesRegex(ValueError, "middle frames"):
            validate_inspection(
                rule,
                {
                    "approved": False,
                    "evidence": "The presenter does not remain visible in the graphic ending.",
                },
            )
        frames, _ = inspect(p, ["delivery_2363"])
        self.assertIn(
            1880, {f["time_ms"] for f in frames if f["delivery_id"] == "delivery_2363"}
        )
        result = solve(p, {"delivery_2364"})
        self.assertEqual(result["allocations"][0]["allocation_usd"], 116)
        self.assertEqual(result["remaining"], 19)
        validate_inspection(
            rule, {"approved": False, "evidence": "Only the animated card appears."}
        )

    def test_copy_and_ids(self):
        p = self.packet(588)
        for claim in [
            "The supplied clearance marks this served creative approved.",
            "The supplied allocation is final.",
            "The reviewer’s suggestion was incorrect.",
            "See delivery-2337.",
        ]:
            with self.subTest(claim=claim), self.assertRaises(ValueError):
                validate_writer(
                    p,
                    solve(p, set()),
                    {
                        "rationale": "Image matches the signed SKU.",
                        "analyzed": [],
                        "creative": [{"reference": claim}],
                    },
                )

    def test_visual_time_and_interval(self):
        p = self.packet(168)
        frames, _ = inspect(p, ["delivery_929", "delivery_930"])

        def claim(d, s):
            return {"creative": [{"source_id": d, "reference": s}]}

        with self.assertRaisesRegex(ValueError, "stills"):
            verify_observations(claim("delivery_929", "At 7240 ms"), frames)
        with self.assertRaisesRegex(ValueError, "stills"):
            verify_observations(claim("delivery_929", "At 5400 ms"), frames)
        verify_observations(claim("delivery_929", "The still depicts phones."), frames)
        frames, _ = inspect(self.packet(246), ["delivery_2113"])
        verify_observations(
            claim("delivery_2113", "Opening 0–933 ms at 166.834 ms"), frames
        )
        with self.assertRaisesRegex(ValueError, "interval"):
            verify_observations(claim("delivery_2113", "Opening 3500–5000 ms"), frames)

    def test_precise_projection_and_division(self):
        p = self.packet(68)
        ledger = solve(p, set())
        for s in ("27.54 orders", "$291/120 = $2.43"):
            with self.assertRaises(ValueError):
                verify_arithmetic({"rationale": s, "analyzed": []}, p, ledger)
        verify_arithmetic(
            {"rationale": "27.52 orders. $291/120 = $2.42", "analyzed": []}, p, ledger
        )

    def test_request_authorized_crop_and_no_full_frame_override(self):
        for n, signed in [(638, True), (639, False), (595, False)]:
            p = self.packet(n)
            frames, _ = inspect(p, [p["rows"][0]["delivery"]["delivery_id"]])
            self.assertEqual(
                any(f["purpose"] == "future signed top 76%" for f in frames), signed
            )
            if signed:
                self.assertIn("signed placement crop", binding_rule(p, p["rows"][0]))

    def test_new_york_is_not_new_balance(self):
        for n in (121, 414):
            self.assertFalse(any(b["reference"] for b in self.packet(n)["rows"]))

    def test_null_dates_and_conditional_wording(self):
        p = self.packet(54)
        ledger = solve(p, set())
        answer = {
            "rationale": "Its settled return rate is 7.63%.",
            "creative": [],
            "analyzed": [],
        }
        with self.assertRaisesRegex(ValueError, "documented settlement"):
            validate_writer(p, ledger, answer)
        for text in (
            "Its reported return rate is 7.63%.",
            "Wait until the settled report arrives.",
        ):
            validate_writer(p, ledger, dict(answer, rationale=text))

    def test_contrast_played_sequences(self):
        p = self.packet(435)
        frames, _ = inspect(p, ["delivery_2249", "delivery_2250"])
        hashes = {
            f["delivery_id"]: f["frame_sha256"]
            for f in frames
            if f["time_ms"] == 6089.423
        }
        self.assertNotEqual(hashes["delivery_2249"], hashes["delivery_2250"])
        # Test sensitivity, without manufacturing a visual authorization.
        self.assertFalse(solve(p, set(hashes))["allocations"])
        choice = solve(p, {"delivery_2249"})["allocations"][0]
        self.assertEqual(
            (choice["ad_variant_id"], choice["allocation_usd"]), ("ad_220", 160)
        )

    def test_market_names_and_bounds_in_public_explanation(self):
        for n, words in [
            (472, ["Midwest", "Northeast", "USD 28 unallocated"]),
            (495, ["Texas", "New York", "USD 0 unallocated"]),
            (643, ["1% to 3%", "USD 140 unallocated", "no booking"]),
        ]:
            p = self.packet(n)
            s = decision_text(p["request"], solve(p, set()))
            for word in words:
                self.assertIn(word, s)

    def test_ambiguous_approval_cannot_release_money(self):
        for n in (157, 162, 171, 257, 276, 435, 581):
            p = self.packet(n)
            blocked = set()
            for b in p["rows"]:
                if not b["scope"]["eligible"] or b["reference"]:
                    continue
                rule = binding_rule(p, b)
                self.assertTrue(rule)
                with self.assertRaises(ValueError):
                    validate_inspection(
                        rule,
                        {"uncertain": True, "approved": True, "evidence": "Unverified"},
                    )
                validate_inspection(
                    rule,
                    {"uncertain": True, "approved": False, "evidence": "Unverified"},
                )
                blocked.add(b["delivery"]["delivery_id"])
            self.assertFalse(solve(p, blocked)["allocations"])

    def test_signed_secondary_rate_and_percentage(self):
        p = self.packet(88)
        ledger = solve(p, set())
        with self.assertRaisesRegex(ValueError, "percentage"):
            verify_arithmetic({"rationale": "3/100 = 2%", "analyzed": []}, p, ledger)
        draft = {
            "rationale": "Review the evidence.",
            "analyzed": [],
            "creative": [],
            "proposal": {"arms": ["a", "b"], "decision_rule": "Switch immediately."},
        }
        with self.assertRaisesRegex(ValueError, "mature results"):
            validate_writer(p, ledger, draft)

    def test_undated_metric_variants(self):
        for n, claim in [
            (307, "Its settled eligible_fold8_return_rate is 7.41%."),
            (397, "Both rates are reported and settled."),
            (235, "Its settled 50 attended demos support this."),
        ]:
            p = self.packet(n)
            with self.assertRaisesRegex(ValueError, "documented settlement"):
                validate_writer(
                    p,
                    solve(p, set()),
                    {"rationale": claim, "creative": [], "analyzed": []},
                )
