"""Adversarial controls operate on copies only, never on the generated CSV."""

import json
from copy import deepcopy

from evaluation.audit import Audit
from evaluation.main import atomic
from sources import digest


def exercise(folders, archive):
    out = folders["scored"] / "mutations"
    audit = Audit(archive)
    results = []

    def fixture(n):
        name = f"case_{n:02}"
        folder = folders["samples"] if n <= 35 or n in (636, 637) else folders["scored"]
        return json.loads(
            (folder / "traces" / (name + ".json")).read_text(encoding="utf8")
        )

    def mutation(n, label, expected, change):
        original = fixture(n)
        assert original["mode"] == "mock"
        r = original["packet"]["request"]
        clean = audit.inspect(r, original["plan"], original)
        if clean:
            raise AssertionError((n, clean))
        t = deepcopy(original)
        row = t["plan"]
        change(row, t)
        if t == original:
            raise AssertionError(f"Mutation did not change the control: {label}")
        # Simulate a faulty producer which also signed its incorrect result.
        t["plan_digest"] = digest(row)
        t["ledger"]["allocations"] = row["allocations_json"]
        t["ledger"]["remaining"] = row["unallocated_budget_usd"]
        problems = audit.inspect(r, row, t)
        changes = []

        def compare(a, b, path):
            if a == b:
                return
            if type(a) == type(b) == dict and a.keys() == b.keys():
                for k in a:
                    compare(a[k], b[k], path + "/" + k)
            elif type(a) == type(b) == list and len(a) == len(b):
                for j, (x, y) in enumerate(zip(a, b)):
                    compare(x, y, path + "/" + str(j))
            else:
                changes.append({"path": path, "before": a, "after": b})

        compare(original, t, "")
        results.append(
            {
                "case_id": r["case_id"],
                "name": label,
                "original": digest(original),
                "clean": "PASS",
                "expected": expected,
                "detected": problems,
                "diff": changes,
                "passed": expected in problems,
            }
        )

    def add(amount, idx=0):
        def fault(row, t):
            row["allocations_json"][idx]["allocation_usd"] += amount
            row["unallocated_budget_usd"] -= amount

        return fault

    def remove_source(name):
        def fault(row, t):
            row["evidence_refs_json"] = [
                x for x in row["evidence_refs_json"] if x["source_id"] != name
            ]

        return fault

    def alter_metric(ad, section, **changes):
        def fault(row, t):
            next(x for x in row["decision_metrics_json"] if x["ad_variant_id"] == ad)[
                section
            ].update(changes)

        return fault

    def swap(ad):
        return lambda row, t: row["allocations_json"][0].update(ad_variant_id=ad)

    def frame(row, t):
        next(x for x in t["frames"] if x["delivery_id"] == "delivery_1978")[
            "time_ms"
        ] = 33500

    def future(row, t):
        t["packet"]["rows"][0]["outcome_reports"][0]["reported_on"] = "2099-12-31"

    def misattribute(row, t):
        x = next(c for c in row["comparisons_json"] if c["status"] == "analyzed")
        x.update(
            varied=["language"], finding="Translation alone accounts for the change."
        )

    mutation(1, "future report", "source history or cutoff", future)
    mutation(
        1,
        "pending becomes zero",
        "secondary reconstruction",
        lambda row, t: next(
            m
            for m in row["decision_metrics_json"]
            if m["secondary"]["status"] == "pending"
        )["secondary"].update(value=0),
    )
    mutation(
        1,
        "false timestamp in proposal",
        "timestamp citation",
        lambda row, t: row["creative_recommendations_json"][0].update(
            reference="00:07–00:08"
        ),
    )
    mutation(
        24,
        "erase measured zero",
        "secondary reconstruction",
        alter_metric("ad_107", "secondary", value=None),
    )
    mutation(
        25,
        "reject equality",
        "secondary reconstruction",
        lambda row, t: next(
            m
            for m in row["decision_metrics_json"]
            if m["ad_variant_id"] == "ad_113"
            and m["scope"]["scope_id"] == "scope_94"
            and m["secondary"]["value"] == 94
        )["secondary"].update(meets_limit=False),
    )
    mutation(
        34,
        "charge a hypothetical experiment",
        "budget",
        lambda row, t: row.update(unallocated_budget_usd=-25),
    )
    mutation(
        55,
        "skip zero-triggered test",
        "conditional zero",
        lambda row, t: row.update(comparisons_json=[]),
    )
    mutation(
        83,
        "treat pending as confirmed zero",
        "cohort arithmetic",
        lambda row, t: next(
            x for x in row["decision_metrics_json"] if x["ad_variant_id"] == "ad_75"
        ).update(qualifying_outcomes=0),
    )
    mutation(54, "fractional booking", "ranking or residual", add(-1))
    mutation(
        62,
        "reopen future capacity",
        "ad cap",
        lambda row, t: row["allocations_json"][0].update(
            scope={"scope_id": "scope_674"}, ad_variant_id="ad_135"
        ),
    )
    mutation(1, "Boston clearance over by $1", "ad cap", add(1, 1))
    mutation(16, "reset London cap", "scope cap", add(1, 2))
    mutation(82, "cross-market overspend", "shared cap", add(15, 1))
    mutation(71, "cite later profile for early delivery", "outside playback", frame)
    mutation(
        71, "omit signed clearance", "missing limit", remove_source("ad-limit_819")
    )
    mutation(71, "fund wrong cut", "creative clearance", swap("ad_201"))
    mutation(
        164,
        "operational dashboard as source",
        "missing controlling report",
        remove_source("outcome-report_1879"),
    )
    mutation(
        161,
        "ignore return reconciliation",
        "missing controlling report",
        remove_source("secondary-report_2500"),
    )
    mutation(
        189,
        "use obsolete passing rate",
        "secondary reconstruction",
        alter_metric("ad_140", "secondary", value=86.73),
    )
    mutation(
        643,
        "copy neighboring guarantee",
        "authorization bound",
        alter_metric("ad_191", "secondary", worst_pct=2),
    )
    mutation(
        642,
        "invent observed rate",
        "secondary reconstruction",
        alter_metric("ad_191", "secondary", value=2, status="confirmed"),
    )
    mutation(
        442,
        "omit market cap",
        "signed forecast",
        lambda row, t: next(
            x for x in row["decision_metrics_json"] if x["ad_variant_id"] == "ad_13"
        )["projection"].update(uninstalls=3),
    )
    mutation(641, "ignore changed CTA", "CTA confound", misattribute)
    mutation(
        107,
        "omit second batch",
        "arm evidence",
        lambda row, t: row["comparisons_json"][0].update(finding="A clear winner"),
    )
    mutation(
        637,
        "approve underfunded test",
        "test funding",
        lambda row, t: row["comparisons_json"][-1].update(fits_budget=True),
    )
    mutation(
        459,
        "inflate roster",
        "test timeline",
        lambda row, t: next(
            x
            for x in [row["comparisons_json"][-1]]
            + row["comparisons_json"][-1]["alternatives"]
            if x["slot"] == "Accelerated"
        ).update(fits_inventory=True),
    )
    mutation(
        12,
        "wrong net contribution",
        "primary reconstruction",
        alter_metric("ad_53", "primary", value=999),
    )
    mutation(
        87,
        "clear pending primary",
        "primary reconstruction",
        alter_metric("ad_13", "primary", status="confirmed"),
    )
    mutation(
        35,
        "omit retrieval",
        "trace order",
        lambda row, t: t["events"].remove("inspect_limits"),
    )
    mutation(
        13,
        "unjustified spend",
        "budget",
        lambda row, t: row.update(unallocated_budget_usd=0),
    )
    mutation(
        2,
        "archive placement",
        "scope eligibility",
        lambda row, t: row["allocations_json"][0]["scope"].update(
            scope_id="scope_invalid"
        ),
    )
    mutation(
        33,
        "fabricated citation",
        "unsupported citation",
        lambda row, t: row["evidence_refs_json"][0].update(detail="Invented claim"),
    )
    mutation(
        107,
        "replace finding but retain arm operands",
        "changed comparison narrative",
        lambda row, t: row["comparisons_json"][0].update(
            finding=row["comparisons_json"][0]["finding"]
            + " The extra line alone caused all the lift."
        ),
    )
    mutation(
        88,
        "change the switch condition",
        "changed proposal",
        lambda row, t: row["comparisons_json"][-1].update(
            decision_rule="Scale immediately."
        ),
    )
    mutation(
        399,
        "change credited unit value",
        "net unit",
        alter_metric("ad_123", "primary", net_unit_usd=900),
    )
    mutation(
        614,
        "substitute an unrelated image",
        "media replay mismatch",
        lambda row, t: t["frames"][0].update(frame_sha256="0" * 64),
    )
    atomic(
        out / "proof.json",
        json.dumps(
            {"command": "py code/main.py --mock", "checks": results},
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
    )
    bad = [x["name"] for x in results if not x["passed"]]
    print(f"Mutations detected {len(results) - len(bad)}/{len(results)}. Missed: {bad}")
    if bad:
        raise SystemExit("Mutation checks failed")
