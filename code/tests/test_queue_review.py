"""Regression cases from the offline review. No published plan or API key required."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import pin_obligations, plan_case
from claims import decision_text, validate_inspection, validate_writer
from evaluation.audit import Audit
from main import semantic_review
from media import inspect
from model import Client
from policy import solve
from sources import DATA, Archive, digest, evidence, read_csv


class ReviewChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Archive()
        cls.requests = {
            r["case_id"]: r for r in read_csv(DATA / "marketing_requests.csv")
        }

    def packet(self, n):
        return self.archive.retrieve(self.requests[f"case_{n}"])

    def ledger(self, n):
        return solve(self.packet(n), set())

    def test_request_wide_gate_and_boundary(self):
        p = self.packet(643)
        result = solve(p, set())
        self.assertEqual(result["allocations"], [])
        self.assertEqual(result["remaining"], 140)
        bound = next(
            c["metric"]["secondary"]
            for c in result["candidates"]
            if c["metric"]["ad_variant_id"] == "ad_191"
        )
        self.assertEqual(
            (bound["best_pct"], bound["worst_pct"], bound["tolerable_additional"]),
            (1, 3, 1),
        )
        q = p["request"]["question"]
        p["request"] = dict(
            p["request"],
            question=q.replace("before spending today", "for that variant only"),
        )
        self.assertEqual(solve(p, set())["allocations"][0]["ad_variant_id"], "ad_107")
        p["request"]["question"] = q.replace(
            "records 1 misroutes", "records 0 misroutes"
        )
        self.assertEqual(solve(p, set())["allocations"][0]["ad_variant_id"], "ad_191")

    def test_audit_rejects_english_spend_despite_matching_ledger(self):
        audit = Audit(self.archive)
        self.addCleanup(audit.db.close)
        client = Client(True)
        self.addCleanup(client.api.close)
        req = self.requests["case_643"]
        row, t, _ = plan_case(req, self.archive, client)
        t["review"] = semantic_review(row, t, client)
        self.assertEqual(audit.inspect(req, row, t), [])
        p = self.packet(643)
        p["request"] = dict(
            req,
            question=req["question"].replace(
                "before spending today", "for that variant only"
            ),
        )
        wrong = solve(p, set())
        t["ledger"] = wrong
        row["allocations_json"] = wrong["allocations"]
        row["unallocated_budget_usd"] = wrong["remaining"]
        row["rationale"] = (
            decision_text(req, wrong)
            + " "
            + t["calls"][-2]["response"]["rationale"].strip()
        )
        t["plan_digest"] = digest(row)
        self.assertIn("ranking or residual", audit.inspect(req, row, t))

    def test_price_and_timing(self):
        t = self.ledger(88)["tests"][0]
        self.assertEqual((t["headroom_usd"], t["result_date"]), (-33, "2026-01-31"))
        self.assertTrue(t["fits_deadline"])
        self.assertFalse(t["fits_booking_decision"])
        for n, minimum, possible in [(121, 27, 28), (182, 24, 25.5)]:
            t = self.ledger(n)["tests"][0]
            self.assertEqual(
                (t["minimum_per_arm_usd"], t["affordable_per_arm_usd"]),
                (minimum, possible),
            )
        self.assertIsNone(self.ledger(122)["tests"][0]["setup_usd"])
        self.assertEqual(self.ledger(433)["tests"][0]["headroom_usd"], 8)

    def test_rendered_amounts_dates_and_signed_terms(self):
        for n, terms in [
            (575, ["USD 75", "USD 35", "USD 40 unallocated"]),
            (293, ["2026-06-03"]),
            (392, ["2026-02-17", "USD 125"]),
            (122, ["No setup fee was quoted"]),
        ]:
            p = self.packet(n)
            statement = decision_text(p["request"], solve(p, set()))
            for term in terms:
                self.assertIn(term, statement)
            self.assertIn(p["request"]["question"], evidence(p)[f"case_{n}"])

    def test_reported_pending_is_not_zero_or_pass(self):
        intent = {"propose_test": True, "creative_required": True}
        pin_obligations(intent, self.packet(232)["request"], self.ledger(232))
        self.assertFalse(intent["propose_test"] or intent["creative_required"])
        self.assertEqual(
            [x["ad_variant_id"] for x in self.ledger(85)["allocations"]], ["ad_97"]
        )

    def test_peer_and_extract(self):
        p = self.packet(190)
        refs = {
            b["delivery"]["delivery_id"]
            for b in p["rows"]
            if b["reference"] and b["ad"]["ad_id"] == "ad_105"
        }
        self.assertEqual(refs, {"delivery_740", "delivery_741"})
        self.assertTrue(
            all(
                b["delivery"]["delivery_date"] <= p["request"]["as_of"]
                for b in p["rows"]
            )
        )
        self.assertIn("delivery_2071", evidence(p))
        self.assertNotIn(
            "ad_105",
            [c["metric"]["ad_variant_id"] for c in solve(p, set())["candidates"]],
        )
        self.assertIn(
            "2696 interactions, 2248 clicks",
            evidence(self.packet(331))["delivery_2187"],
        )

    def test_crop_is_forward_looking_and_only_when_authorized(self):
        for n in [52, 457, 595]:
            p = self.packet(n)
            did = p["rows"][0]["delivery"]["delivery_id"]
            frames, _ = inspect(p, [did])
            views = {f["purpose"]: f for f in frames if f["delivery_id"] == did}
            if n == 595:
                self.assertEqual(set(views), {"historical"})
            else:
                crop = views["future signed top 76%"]
                self.assertEqual(
                    crop["height"], views["historical"]["height"] * 76 // 100
                )
                self.assertNotEqual(
                    crop["frame_sha256"], views["historical"]["frame_sha256"]
                )

    def test_visual_evidence(self):
        for n, approved, detail in [
            (75, True, "Headline promises breakdown by project."),
            (52, False, "No evidence of the required crop."),
            (376, False, "Cannot verify test-mode destination."),
        ]:
            rule = self.packet(n)["rows"][0]["limit"]["reason"]
            with self.assertRaises(ValueError):
                validate_inspection(rule, {"approved": approved, "evidence": detail})
        validate_inspection(
            self.packet(376)["rows"][0]["limit"]["reason"],
            {"approved": False, "evidence": "Title only, no checkout or payment list."},
        )

    def test_unsupported_statements(self):
        for n, claim in [
            (59, "Its settled cancellation rate is 6.19%."),
            (222, "The supplied clearance marks both eligible."),
            (85, "Pending alone is not a stated exclusion."),
            (575, "Book USD 75 only."),
            (643, "Book the English variant."),
            (331, "No engagement target."),
            (458, "This yields 25.55 orders."),
            (406, "The propose_test switch is false."),
            (76, "The reported proxy cannot be used."),
            (
                329,
                "Verify whether the aggregate counts qualify using individual receipts.",
            ),
            (446, "The test is not feasible within the stated placement cap."),
        ]:
            with self.subTest(n=n), self.assertRaises(ValueError):
                validate_writer(
                    self.packet(n),
                    self.ledger(n),
                    {"rationale": claim, "analyzed": [], "creative": []},
                )
        validate_writer(
            self.packet(59),
            self.ledger(59),
            {
                "rationale": "The reported cancellation rate is 6.19%.",
                "analyzed": [],
                "creative": [],
            },
        )

    def test_controlled_trials(self):
        for n, expected, treatment in [
            (82, "preview", "Add a result before everything"),
            (153, "concrete illustrative", "Change headline"),
            (195, "specific flavor", "Show one featured flavor"),
            (264, "finance-specific", "Target finance"),
            (595, "location errors", "Change storefront"),
            (618, "workflow", "Add a workflow"),
        ]:
            with self.subTest(n=n), self.assertRaisesRegex(ValueError, expected):
                validate_writer(
                    self.packet(n),
                    self.ledger(n),
                    {
                        "rationale": "Compare eligible variants.",
                        "analyzed": [],
                        "creative": [],
                        "proposal": {
                            "arms": ["Original", treatment],
                            "decision_rule": "Compare settled costs.",
                        },
                    },
                )
        with self.assertRaisesRegex(ValueError, "format identical"):
            validate_writer(
                self.packet(283),
                self.ledger(283),
                {
                    "rationale": "No comparable engagement definition.",
                    "analyzed": [],
                    "creative": [
                        {"source_id": "ad_44", "proposed_change": "Test a glow."}
                    ],
                    "proposal": {
                        "arms": [
                            "Keep ad_41 current creative",
                            "Use still-image visual with glow",
                        ],
                        "decision_rule": "Compare settled costs.",
                    },
                },
            )

    def test_sampled_times_and_source_hashes(self):
        frames, _ = inspect(self.packet(375), ["delivery_2420"])
        views = {
            f["time_ms"]: f["frame_sha256"][:12]
            for f in frames
            if f["delivery_id"] == "delivery_2420"
        }
        self.assertEqual(views[6766.667], "7e30326ac6bb")
        self.assertEqual(views[10500], "7148ecd5dc83")
