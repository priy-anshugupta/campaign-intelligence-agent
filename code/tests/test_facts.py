"""Regression excerpts from the live pilot, plus supported counterexamples."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import binding_rule
from facts import compact_packet, validate_prose, verified_facts
from policy import solve
from sources import DATA, Archive, read_csv


class Prose(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = Archive()
        cls.r = {x["case_id"]: x for x in read_csv(DATA / "marketing_requests.csv")}

    def facts(self, n):
        p = self.a.retrieve(self.r[f"case_{n}"])
        return verified_facts(
            p,
            solve(p, set()),
            {
                b["delivery"]["delivery_id"]: binding_rule(p, b)
                for b in p["rows"]
                if binding_rule(p, b) and b["scope"]["eligible"]
            },
        )

    def inject(self, n, bad, good, expected):
        facts = self.facts(n)

        def draft(text):
            return {
                "rationale": text,
                "creative": [],
                "analyzed": [],
                "proposal": {"arms": ["control", "test"]},
            }

        with self.assertRaisesRegex(ValueError, expected):
            validate_prose(facts, draft(bad))
        validate_prose(facts, draft(good))

    def test_duration(self):
        self.inject(
            435,
            "The handoff requires a solo kitchen-counter sequence throughout the footage that played.",
            "The window must include a solo kitchen-counter sequence. The counter setting remains unclear.",
            "continuous visibility",
        )

    def test_negated_duration(self):
        self.inject(
            216,
            "The signed terms require the cue to be visible continuously.",
            "The signed terms require that cue to be visible in the served window, not continuously.",
            "continuous visibility",
        )

    def test_visual_hero(self):
        from claims import validate_inspection

        rule = next(iter(self.facts(101)["mandatory_terms"].values()))["terms"]
        with self.assertRaisesRegex(ValueError, "pictured hero"):
            validate_inspection(
                rule, {"approved": False, "evidence": "One cup but copy offers matcha."}
            )
        validate_inspection(
            rule, {"approved": False, "evidence": "Two served cups with a matcha hero."}
        )

    def test_own_caption(self):
        from claims import validate_inspection

        rule = next(iter(self.facts(457)["mandatory_terms"].values()))["terms"]
        with self.assertRaisesRegex(ValueError, "own supplied caption"):
            validate_inspection(
                rule,
                {
                    "approved": False,
                    "evidence": "The crop removes the address but caption adds a line.",
                },
            )
        validate_inspection(
            rule,
            {
                "approved": True,
                "evidence": "The top 76% crop removes the address. Existing caption and CTA unchanged.",
            },
        )

    def test_conditional_inventory(self):
        from claims import validate_inspection

        rule = next(iter(self.facts(409)["mandatory_terms"].values()))["terms"]
        with self.assertRaisesRegex(ValueError, "availability"):
            validate_inspection(
                rule,
                {
                    "approved": False,
                    "evidence": "Shows both cues but does not establish that inventory is available.",
                },
            )

    def test_net_amounts(self):
        from claims import verify_arithmetic

        packet = self.a.retrieve(self.r["case_577"])
        ledger = solve(packet, set())
        for text in ("$5,936 gross", "$4,744.64 net contribution"):
            with self.assertRaisesRegex(ValueError, "historical net"):
                verify_arithmetic({"rationale": text, "analyzed": []}, packet, ledger)
        verify_arithmetic(
            {"rationale": "$5,928 gross and $4,736.64 net", "analyzed": []},
            packet,
            ledger,
        )

    def test_unchanged_destination(self):
        from claims import validate_inspection

        with self.assertRaisesRegex(ValueError, "Reuse the existing"):
            validate_inspection(
                "Destination must stay unchanged.",
                {
                    "approved": False,
                    "evidence": "Both cues visible but no destination was supplied.",
                },
            )

    def test_walkthrough_copy(self):
        from claims import validate_inspection

        with self.assertRaisesRegex(ValueError, "Walkthrough copy"):
            validate_inspection(
                "Walkthrough copy",
                {
                    "approved": False,
                    "evidence": "The copy says take the campaign from draft to published but no walkthrough is shown.",
                },
            )

    def test_held_recommendation(self):
        from claims import validate_writer

        with self.assertRaisesRegex(ValueError, "No ad has verified"):
            validate_writer(
                {"request": {"question": "test"}},
                {"allocations": [], "uncertain_deliveries": ["delivery_1"]},
                {"rationale": "Choose ad_1: its artwork is suitable."},
            )

    def test_gross_return(self):
        from claims import verify_arithmetic

        packet = self.a.retrieve(self.r["case_569"])
        ledger = solve(packet, set())
        with self.assertRaisesRegex(ValueError, "net_per_spend_usd"):
            verify_arithmetic(
                {"rationale": "The return is $5.65 per dollar.", "analyzed": []},
                packet,
                ledger,
            )
        verify_arithmetic(
            {"rationale": "$4.65 net per dollar.", "analyzed": []}, packet, ledger
        )

    def test_negated_walkthrough(self):
        from claims import validate_inspection

        packet = self.a.retrieve(self.r["case_572"])
        check = {
            "delivery_id": "delivery_2316",
            "approved": False,
            "evidence": "Neither specifies taking a campaign from draft to published.",
        }
        validate_inspection("Walkthrough copy", check, packet)
        with self.assertRaisesRegex(ValueError, "Walkthrough copy"):
            validate_inspection(
                "Walkthrough copy", dict(check, delivery_id="delivery_2315"), packet
            )

    def test_market(self):
        self.inject(
            472,
            "Do not book the Midwest line yet: its positive historical result does not supply a placement-approval record.",
            "Midwest remains funded at its eligible scope ceiling.",
            "funded market",
        )
        self.assertIn(
            ("Midwest", 35),
            [(x["market"], x["usd"]) for x in self.facts(472)["funded"]],
        )

    def test_identity(self):
        valid = "secondary-report_2497 links delivery_2486 to ad_191."
        self.inject(
            643,
            valid
            + " The audit itself and Spanish delivery's identity cannot be independently verified in the records.",
            valid + " The request supplies the two unresolved checkouts.",
            "identity is verified",
        )

    def test_final_zero(self):
        self.inject(
            168,
            "The final report gives zero. This supports considering the account-note follow-up test.",
            "The final zero meets the test trigger. Recommend the follow-up test.",
            "final reconciled zero",
        )
        self.assertEqual(
            self.facts(168)["test_triggers"][0]["report"], "outcome-report_1895"
        )

    def test_explicit_duration(self):
        facts = self.facts(435)
        for rule in facts["mandatory_terms"].values():
            rule["continuous_required"] = True
        validate_prose(
            facts,
            {
                "rationale": "The contract requires visibility throughout.",
                "creative": [],
                "analyzed": [],
            },
        )

    def test_compact_sources(self):
        for n in (435, 472, 643, 168):
            p = self.a.retrieve(self.r[f"case_{n}"])
            z = compact_packet(p)
            for b in p["rows"]:
                for k in ("ad", "scope"):
                    self.assertEqual(z["entities"][b["delivery"][k + "_id"]], b[k])

    def test_inspector_and_writer_cannot_disagree(self):
        from facts import validate_duration

        p = self.a.retrieve(self.r["case_435"])
        rules = {
            b["delivery"]["delivery_id"]: binding_rule(p, b)
            for b in p["rows"]
            if binding_rule(p, b)
        }
        terms = rules["delivery_2250"]
        bad = {
            "approved": False,
            "evidence": "The played sequence is not solo throughout.",
        }
        with self.assertRaisesRegex(ValueError, "duration"):
            validate_duration(terms, bad)
        validate_duration(terms + " Must be visible throughout.", bad)
        facts = verified_facts(p, solve(p, set(rules)), rules)
        for s in [
            "ad_220 is the placement-compatible Atlanta first-basket creative.",
            "ad_220 is the rollout-ready option.",
        ]:
            with self.assertRaisesRegex(ValueError, "vetoed"):
                validate_prose(facts, {"rationale": s, "creative": [], "analyzed": []})
