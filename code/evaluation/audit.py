"""Reconstruct the decision using an independently queried, read-only SQLite connection."""

import re
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal as D
from math import ceil

from claims import (
    decision_text,
    validate_inspection,
    validate_writer,
    verify_arithmetic,
    verify_observations,
)
from facts import validate_duration, validate_prose, verified_facts
from media import inspect
from sources import DATA, HEADER, compact, digest, evidence


def money(x):
    if type(x) not in (int, float) or not D(str(x)).is_finite() or D(str(x)) * 100 % 1:
        raise ValueError("invalid dollar amount")
    return D(str(x))


def pair(item):
    return item["scope"]["scope_id"], item["ad_variant_id"]


def match(value, expected):
    if expected is None:
        return value is None
    return type(value) in (int, float) and abs(D(str(value)) - expected) <= D("0.005")


class Audit:
    def __init__(self, archive):
        self.archive = archive
        self.db = sqlite3.connect(":memory:", uri=True)
        self.db.row_factory = sqlite3.Row
        for path in DATA.glob("*.sqlite"):
            self.db.execute(
                f'ATTACH ? AS "{path.stem}_db"', (path.as_uri() + "?mode=ro",)
            )
        self.db.execute("PRAGMA query_only=ON")

    def inspect(self, req, row, trace):
        issues = []

        def check(predicate, code):
            if not predicate and code not in issues:
                issues.append(code)

        try:
            self._inspect(req, row, trace, check)
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            ArithmeticError,
            StopIteration,
            AttributeError,
        ) as e:
            issues.append("invalid structure: " + type(e).__name__)
        return issues

    def _inspect(self, r, row, t, check):
        key = r["case_id"]
        check(
            list(row) == HEADER and row["case_id"] == t["case_id"] == key,
            "identity/header",
        )
        check(
            isinstance(row["rationale"], str) and row["rationale"].strip(),
            "missing rationale",
        )
        for k in HEADER:
            if k.endswith("_json"):
                check(
                    isinstance(row[k], list)
                    and all(isinstance(x, dict) for x in row[k]),
                    "array shape",
                )
        packet = self.archive.retrieve(r)
        check(digest(t["packet"]) == digest(packet), "source history or cutoff")
        check(
            t["events"]
            == [
                "load_case",
                "inspect_reports",
                "inspect_limits",
                "inspect_comparison",
                "inquiry",
                "inspect_creative",
                "solve",
                "explain",
                "render",
            ],
            "trace order",
        )
        calls = [x for x in t["calls"] if "response" in x and "error" not in x]
        stages = [x["stage"] for x in calls]
        if "revision" in t:
            check(
                stages[-4:] == ["Answer", "Verdict", "Answer", "Verdict"],
                "repair order",
            )
            check(
                calls[-3]["response"] == t["revision"]["review"],
                "initial review mismatch",
            )
            check(
                decision_text(r, t["ledger"])
                + " "
                + calls[-4]["response"]["rationale"].strip()
                == t["revision"]["plan"]["rationale"],
                "initial explanation mismatch",
            )
            stages = stages[:-2]
        check(
            stages
            in (
                ["Inquiry", "Inspection", "Answer", "Verdict"],
                ["Inquiry", "Answer", "Verdict"],
            ),
            "missing model step",
        )
        check(calls[-1]["response"] == t["review"], "review mismatch")
        check(
            all(
                (x["model"] == "offline-mock") == (t["mode"] == "mock")
                for x in t["calls"]
            ),
            "mode",
        )
        try:
            verify_observations(calls[-2]["response"], t["frames"])
            verify_arithmetic(calls[-2]["response"], packet, t["ledger"])
        except ValueError as error:
            check(False, "unsupported observation: " + str(error))
        if t["mode"] == "live":
            check(all(x.get("usage") for x in calls), "missing usage")
            check(
                all(
                    c.get("service_tier") == "flex"
                    for c in calls
                    if c["model"] == "gpt-6-luna"
                ),
                "invalid Luna service tier",
            )
            from agent import binding_rule, check_claims

            rules = {
                b["delivery"]["delivery_id"]: binding_rule(packet, b)
                for b in packet["rows"]
                if binding_rule(packet, b)
                and not b["reference"]
                and b["scope"]["eligible"]
            }
            check(
                all(x["approved"] or x["delivery_id"] in rules for x in t["checks"]),
                "unsupported placement restriction",
            )
            try:
                for placement in t["checks"]:
                    validate_duration(
                        rules.get(placement["delivery_id"], ""), placement
                    )
                    validate_inspection(
                        rules.get(placement["delivery_id"], ""), placement, packet
                    )
                check_claims(row["rationale"], rules)
                facts = verified_facts(packet, t["ledger"], rules)
                check(facts == t["verified_facts"], "changed verified facts")
                validate_prose(facts, calls[-2]["response"])
                validate_writer(packet, t["ledger"], calls[-2]["response"])
            except ValueError as error:
                check(False, "unsupported explanation: " + str(error))
            check("offline mock" not in row["rationale"].lower(), "mock contamination")
        check(t["plan_digest"] == digest(row), "plan digest")
        check(
            t["ledger"]["allocations"] == row["allocations_json"]
            and t["ledger"]["remaining"] == row["unallocated_budget_usd"],
            "trace ledger",
        )
        check(
            decision_text(r, t["ledger"])
            + " "
            + calls[-2]["response"]["rationale"].strip()
            == row["rationale"],
            "explanation mismatch",
        )
        check(
            calls[-2]["response"]["creative"] == row["creative_recommendations_json"],
            "creative mismatch",
        )
        if "Inspection" in stages:
            check(calls[1]["response"]["checks"] == t["checks"], "clearance mismatch")
        from agent import arm_facts, arm_links

        links = arm_links(packet)
        written = calls[-2]["response"]
        originals = {c["comparison_id"]: c for c in written["analyzed"]}
        check(set(originals) == set(links), "trace comparison coverage")
        for comp in row["comparisons_json"]:
            if comp["status"] == "analyzed" and comp["comparison_id"] in originals:
                cid = comp["comparison_id"]
                src = originals[cid]
                check(
                    comp["finding"]
                    == arm_facts(links[cid], t["ledger"], packet) + " " + src["finding"]
                    and all(
                        comp[field] == src[field] for field in ("varied", "held_fixed")
                    ),
                    "changed comparison narrative",
                )
            elif comp["status"] == "proposed":
                check(
                    written["proposal"]
                    and all(comp.get(k) == v for k, v in written["proposal"].items()),
                    "changed proposal",
                )
        refs = {x["source_id"]: x["detail"] for x in row["evidence_refs_json"]}
        catalog = evidence(packet)
        check(
            key in refs and len(refs) == len(row["evidence_refs_json"]),
            "citation uniqueness",
        )
        check(
            all(catalog.get(k) == v and v for k, v in refs.items()),
            "unsupported citation",
        )
        claims = compact(
            [
                row["rationale"],
                row["comparisons_json"],
                row["creative_recommendations_json"],
            ]
        )
        mentioned = set(
            re.findall(
                r"\b(?:case|ad|scope|delivery|ad-limit|outcome-report|secondary-report|video-segment|ab-test)_\d+\b",
                claims,
            )
        )
        check(mentioned <= refs.keys(), "uncited claim")
        for rec in row["creative_recommendations_json"]:
            check(
                rec["source_id"] in refs
                and all(
                    isinstance(rec[x], str) and rec[x].strip()
                    for x in ["element", "proposed_change", "reference"]
                ),
                "creative evidence",
            )
            check(
                rec["ad_variant_id"] is None or rec["ad_variant_id"] in refs,
                "creative identity",
            )
        check(
            not t["intent"]["creative_required"]
            or row["creative_recommendations_json"],
            "missing creative",
        )
        rebuilt, _ = inspect(packet, t["intent"]["inspect_deliveries"])
        check(digest(rebuilt) == digest(t["frames"]), "media replay mismatch")
        if t["frames"]:
            check("Inspection" in stages, "no inspection")
            check(
                calls[1]["images"] > 0 and calls[-1]["images"] > 0, "media not reviewed"
            )
        known = {b["delivery"]["delivery_id"]: b for b in packet["rows"]}
        frame_times = defaultdict(set)
        for frame in t["frames"]:
            b = known[frame["delivery_id"]]
            check(
                frame["path"] in b["ad"]["media_path"].splitlines()
                and frame["ad_id"] == b["ad"]["ad_id"],
                "wrong asset",
            )
            if frame["time_ms"] is not None:
                frame_times[frame["delivery_id"]].add(frame["time_ms"])
                intervals = b["video_segment_metrics"]
                check(
                    not intervals
                    or any(
                        x["segment_start_ms"] <= frame["time_ms"] < x["segment_end_ms"]
                        for x in intervals
                    ),
                    "outside playback",
                )
        check(
            t["ledger"].get("uncertain_deliveries", [])
            == [c["delivery_id"] for c in t["checks"] if c.get("uncertain")],
            "placement uncertainty",
        )
        for candidate in t["ledger"]["candidates"]:
            check(
                candidate["region"]
                == known[candidate["deliveries"][0]]["scope"]["region"],
                "market label",
            )
        blocked = set()
        for record in t["checks"]:
            delivery = record["delivery_id"]
            if record["frame_ms"] is not None:
                check(record["frame_ms"] in frame_times[delivery], "unseen frame")
            if not record["approved"]:
                blocked.add(delivery)
        if "Inspection" in stages:
            check(
                {x["delivery_id"] for x in t["checks"]}
                == {
                    k
                    for k, b in known.items()
                    if b["scope"]["eligible"] and not b["reference"]
                },
                "missing clearance",
            )
        for k, b in known.items():
            if (
                b["video_segment_metrics"]
                and b["scope"]["eligible"]
                and not b["reference"]
            ):
                check(frame_times[k], "missing video")
                for segment in b["video_segment_metrics"]:
                    check(
                        any(
                            segment["segment_start_ms"]
                            <= pts
                            < segment["segment_end_ms"]
                            for pts in frame_times[k]
                        ),
                        "uninspected segment",
                    )
        for rec in row["creative_recommendations_json"]:
            sid = rec["source_id"]
            if sid.startswith("video-segment_"):
                found = [
                    (b, s)
                    for b in known.values()
                    for s in b["video_segment_metrics"]
                    if s["segment_report_id"] == sid
                ]
                check(len(found) == 1, "invalid segment citation")
                if found:
                    b, s = found[0]
                    check(
                        rec["ad_variant_id"] in (None, b["ad"]["ad_id"]),
                        "segment ad mismatch",
                    )
                    stamps = [
                        round((int(mm) * 60 + float(ss)) * 1000)
                        for mm, ss in re.findall(
                            r"(\d+):(\d+(?:\.\d+)?)", rec["reference"]
                        )
                    ]
                    if stamps:
                        check(
                            s["segment_start_ms"] <= stamps[0] < s["segment_end_ms"],
                            "timestamp citation",
                        )
        self.verify_accounting(r, row, refs, blocked, check)
        verify_tests(packet, row, t, money(row["unallocated_budget_usd"]), check)

    def verify_accounting(self, r, row, refs, blocked, check):
        """Recompute monetary and metric facts without relying on writer or trace version."""
        key, cut, q = r["case_id"], r["as_of"], r["question"]
        metrics = {pair(m): m for m in row["decision_metrics_json"]}
        check(len(metrics) == len(row["decision_metrics_json"]), "duplicate metric")
        actual = {}
        spend = defaultdict(D)
        for entry in row["allocations_json"]:
            p = pair(entry)
            amount = money(entry["allocation_usd"])
            check(p not in actual and amount > 0, "duplicate or nonpositive allocation")
            actual[p] = amount
            spend[p[0]] += amount
        budget = D(r["budget_usd"])
        balance = money(row["unallocated_budget_usd"])
        check(balance >= 0 and sum(actual.values()) + balance == budget, "budget")
        groups = defaultdict(list)
        for b in self.db.execute(
            """SELECT d.*,s.max_spend_usd AS room,s.region FROM delivery_report d
                JOIN case_scopes s USING(scope_id) JOIN ads a USING(ad_id)
                WHERE s.case_id=? AND s.eligible=1 AND a.campaign_id=? AND a.ad_source='campaign'
                AND d.delivery_date<=?""",
            (key, r["campaign_id"], cut),
        ):
            groups[b["scope_id"], b["ad_id"]].append(b)
        check(
            metrics.keys() == groups.keys() and actual.keys() <= groups.keys(),
            "scope eligibility",
        )
        ranking, ceilings, scopes = [], {}, {}
        worst_checks = []
        objective = r["objective"]
        terms = {
            ad: D(value)
            for value, ad in re.findall(
                r"\$(\d+) (?:per qualifying unit )?for (ad_\d+)", q
            )
        }
        fixed = "complete block" in q or "full-budget alternatives" in q
        exclusive = fixed or "one more $" in q
        for p, ds in groups.items():
            sc, ad = p
            m = metrics[p]
            lim = self.db.execute(
                """SELECT * FROM ad_limits WHERE scope_id=? AND ad_id=?
                AND reported_on<=? AND effective_on<=? ORDER BY effective_on DESC,reported_on DESC LIMIT 1""",
                (sc, ad, cut, cut),
            ).fetchone()
            cap = D(str(lim["max_spend_usd"])) if lim else budget
            if lim:
                check(lim["limit_id"] in refs, "missing limit")
                if lim["remaining_capacity"] == 0:
                    cap = D(0)
            room = D(str(ds[0]["room"])) if ds[0]["room"] is not None else budget
            scopes[sc] = room
            check(spend[sc] <= room, "scope cap")
            check(actual.get(p, 0) <= cap, "ad cap")
            h = sum(D(str(d["spend_usd"])) for d in ds)
            count = num = den = 0
            quality = valid = True
            primary_status = secondary_status = "confirmed"
            for d in ds:
                did = d["delivery_id"]
                result = self.db.execute(
                    """SELECT * FROM outcome_reports WHERE delivery_id=? AND
                    stage='outcome' AND event=? AND reported_on<=? AND
                    coalesce(measurement_definition,'') NOT LIKE '%placeholder%' AND
                    coalesce(measurement_definition,'') NOT LIKE '%operational dashboard%'
                    ORDER BY reported_on DESC LIMIT 1""",
                    (did, r["success_event"], cut),
                ).fetchone()
                audit = self.db.execute(
                    """SELECT * FROM secondary_reports WHERE delivery_id=?
                    AND metric=? AND reported_on<=? ORDER BY reported_on DESC LIMIT 1""",
                    (did, r["secondary_metric"], cut),
                ).fetchone()
                check({did, ad, sc} <= refs.keys(), "missing cohort source")
                for rec in (result, audit):
                    if rec:
                        check(rec["report_id"] in refs, "missing controlling report")
                if (
                    not result
                    or result["count"] is None
                    or (result["settles_on"] or "") > cut
                ):
                    primary_status = (
                        "pending" if result and result["settles_on"] else "unavailable"
                    )
                    valid = False
                else:
                    count += result["count"]
                if audit:
                    den += audit["denominator"] or 0
                if (
                    not audit
                    or audit["numerator"] is None
                    or (audit["settles_on"] or "") > cut
                    or not audit["denominator"]
                ):
                    quality = False
                    secondary_status = (
                        "pending" if audit and audit["settles_on"] else "unavailable"
                    )
                else:
                    num += audit["numerator"]
            primary, secondary = m["primary"], m["secondary"]
            check(
                match(m["spend_usd"], h)
                and m["qualifying_outcomes"] == (count if valid else None),
                "cohort arithmetic",
            )
            ceiling = D(r["secondary_limit_pct"])
            rate = D(100 * num) / den if quality else None
            passes = (
                (
                    rate <= ceiling
                    if r["secondary_operator"] == "<="
                    else rate >= ceiling
                )
                if quality
                else None
            )
            if "worst-case" in q and not quality:
                seen = int(re.search(r"records (\d+) misroutes", q)[1])
                missing = den - int(re.search(r"(\d+) have been adjudicated", q)[1])
                low, high = 100 * D(seen) / den, 100 * D(seen + missing) / den
                passes = True if high <= ceiling else None
                worst_checks.append(high <= ceiling)
                check(
                    match(secondary["best_pct"], low)
                    and match(secondary["worst_pct"], high)
                    and secondary["worst_case_authorized"] == bool(passes)
                    and secondary["tolerable_additional"]
                    == min(missing, int(ceiling * den / 100) - seen),
                    "authorization bound",
                )
            check(
                secondary["name"] == r["secondary_metric"]
                and secondary["unit"] == "percent"
                and secondary["operator"] == r["secondary_operator"]
                and match(secondary["limit"], ceiling)
                and secondary["numerator"] == (num if quality else None)
                and secondary["denominator"] == (den or None)
                and secondary["status"] == secondary_status
                and secondary["meets_limit"] is passes
                and match(secondary["value"], rate),
                "secondary reconstruction",
            )
            if "Require zero live-mode" in q:
                other = self.db.execute(
                    """SELECT * FROM secondary_reports WHERE delivery_id=? AND
                    metric='live_mode_misrouting_rate' AND reported_on<=? ORDER BY reported_on DESC LIMIT 1""",
                    (did, cut),
                ).fetchone()
                check(
                    other
                    and other["report_id"] in refs
                    and secondary["live_mode_review"] == dict(other),
                    "routing audit",
                )
                passes = passes and other and other["numerator"] == 0
            amount = cap if fixed else h
            units = int(count * amount // h) if fixed else count
            value = None
            score = D(0)
            if valid:
                if objective == "cost_per_outcome":
                    value = h / count if count else None
                    score = count / h
                elif objective == "max_confirmed_outcomes":
                    value = D(units)
                    score = value if fixed else value / h
                else:
                    unit = (
                        D(r["outcome_value_usd"])
                        if r["outcome_value_usd"]
                        else terms.get(ad)
                    )
                    if unit is None and lim:
                        term = re.search(r"Contribution is \$([\d.]+)", lim["reason"])
                        if term:
                            unit = D(term[1]) - D(r["incentive_cost_usd"] or "0")
                    if unit is not None:
                        check(match(primary.get("net_unit_usd"), unit), "net unit")
                        value = units * unit - amount
                        score = value if fixed else value / h
                primary_status = (
                    "unavailable"
                    if value is None
                    else ("projected" if fixed else "confirmed")
                )
                if fixed:
                    check(
                        primary.get("projected_outcomes") == units
                        and primary.get("reservation_usd") == float(cap),
                        "forecast",
                    )
            if objective == "net_value" and value is not None and not fixed:
                check(
                    match(primary.get("net_per_spend_usd"), value / h), "net per dollar"
                )
            check(
                primary["name"] == objective
                and primary["status"] == primary_status
                and primary["unit"]
                == ("count" if objective == "max_confirmed_outcomes" else "USD")
                and match(primary["value"], value),
                "primary reconstruction",
            )
            min_count = re.search(r"at least (\d+) confirmed outcomes", q)
            authorized = not any(d["delivery_id"] in blocked for d in ds)
            if not authorized:
                check(p not in actual, "creative clearance")
            ceilings[p] = min(room, cap) if authorized else D(0)
            if (
                passes
                and score > 0
                and authorized
                and (not min_count or count >= int(min_count[1]))
            ):
                if not fixed or cap <= room:
                    ranking.append((-score, -count, p))
            elif "combined projected" not in q:
                check(p not in actual, "unsupported spend")
        expected = {}
        group = re.search(r"shared cap covers (ad_\d+) and (ad_\d+)", q)
        if group:
            members = set(group.groups())
            _, limit = max(
                (dt, D(v))
                for dt, v in re.findall(r"effective on ([\d-]+) (?:is|was) \$(\d+)", q)
                if dt <= cut
            )
            check(
                sum(v for p, v in actual.items() if p[1] in members) <= limit,
                "shared cap",
            )
        if "combined projected" in q:
            # Independent check of the supplied signed schedule. The two $60 blocks yield 20
            # versus 17 for the exclusive bundle. Only the bundle clears the local 12% rule.
            local = "in every funded market" in q
            for p in groups:
                if (groups[p][0]["region"], p[1]) in [
                    ("Seattle", "ad_13"),
                    ("Boston", "ad_12"),
                ]:
                    seattle = p[1] == "ad_13"
                    expected[p] = (42 if seattle else 58) if local else 60
                    forecast = metrics[p].get("projection", {})
                    vector = (
                        (10, 1, 12)
                        if local and seattle
                        else (7, 1, 18)
                        if local
                        else (12, 3, 20)
                        if seattle
                        else (8, 1, 20)
                    )
                    check(
                        tuple(
                            forecast.get(x)
                            for x in ["orders", "uninstalls", "installs"]
                        )
                        == vector,
                        "signed forecast",
                    )
        else:
            available = budget
            for _, _, p in sorted(ranking):
                x = min(available, ceilings[p], scopes[p[0]])
                if group and p[1] in members:
                    x = min(x, limit)
                    limit -= x
                if x > 0:
                    expected[p] = x
                    scopes[p[0]] -= x
                    available -= x
                    if exclusive:
                        break
        if (
            "before spending today" in q.lower()
            and "worst-case rate" in q.lower()
            and (not worst_checks or not all(worst_checks))
        ):
            expected = {}
            check(not actual, "failed request-wide audit prerequisite")
        check(expected == actual, "ranking or residual")


def verify_tests(packet, row, t, balance, check):
    q = packet["request"]["question"]
    arms = defaultdict(lambda: defaultdict(list))
    for b in packet["rows"]:
        if not b["reference"]:
            for a in b["ab_tests"]:
                arms[a["comparison_id"]][a["arm_id"]].append(a["delivery_id"])
    seen = set()
    proposals = []
    for comp in row["comparisons_json"]:
        for label in ("arms", "varied", "held_fixed"):
            check(
                isinstance(comp[label], list)
                and comp[label]
                and all(isinstance(x, str) and x.strip() for x in comp[label]),
                "comparison shape",
            )
        if comp["status"] == "proposed":
            proposals.append(comp)
            check(
                comp["comparison_id"] is None
                and len(comp["arms"]) == 2
                and comp["decision_rule"].strip(),
                "test design",
            )
            continue
        cid = comp["comparison_id"]
        check(
            comp["status"] == "analyzed" and cid in arms and cid not in seen,
            "comparison identity",
        )
        seen.add(cid)
        check(sorted(comp["arms"]) == sorted(arms[cid]), "arm coverage")
        for arm, ids in arms[cid].items():
            check(
                arm in comp["finding"]
                and set(ids) <= set(re.findall(r"delivery_\d+", comp["finding"])),
                "arm evidence",
            )
        for c in t["ledger"]["candidates"]:
            if any(set(c["deliveries"]) & set(ids) for ids in arms[cid].values()):
                m = c["metric"]
                check(
                    m["ad_variant_id"] in comp["finding"]
                    and str(m["spend_usd"]) in comp["finding"],
                    "arm operands",
                )
                if m["secondary"]["status"] == "pending":
                    check("pending" in comp["finding"], "pending arm")
        if "CTA changed" in str(packet["rows"]):
            check(
                re.search(
                    r"CTA|button|call.to.action|learn more", str(comp), re.IGNORECASE
                ),
                "CTA confound",
            )
    check(seen == set(arms), "comparison coverage")
    check(len(proposals) == int(t["intent"]["propose_test"]), "proposal count")
    if "only if the current cohort" in q:
        target = re.search(r"for (ad_\d+) only if", q)[1]
        zero = any(
            m["ad_variant_id"] == target and m["qualifying_outcomes"] == 0
            for m in row["decision_metrics_json"]
        )
        check(bool(proposals) == zero, "conditional zero")
    notes = " ".join((b["limit"] or {}).get("reason", "") for b in packet["rows"])
    price = re.search(r"\$(\d+)(?: of media)?(?: per arm| for each arm|-per-arm)", q)
    if price or "day zero" in notes:
        check(len(proposals) == 1, "missing priced test")
        if not proposals:
            return
        proposal = proposals[0]
        if price:
            fee = re.search(r"one-time \$(\d+)", q)
            cost = 2 * int(price[1]) + (int(fee[1]) if fee else 0)
            check("fits_deadline" not in proposal, "invented deadline")
            setup = int(fee[1]) if fee else 0
            check(
                proposal.get("minimum_per_arm_usd") == int(price[1])
                and proposal.get("setup_quoted") == bool(fee)
                and proposal.get("setup_usd") == (setup if fee else None)
                and money(proposal["headroom_usd"]) == balance - cost
                and money(proposal["affordable_per_arm_usd"])
                == max(0, (balance - setup) * 100 // 2) / D(100),
                "test floor or affordability",
            )
        else:
            if "Accelerated" in notes:
                check(len(proposal.get("alternatives", [])) == 1, "alternative slot")
                avail = int(re.search(r"(\d+) approved unique", notes)[1])
                variants = {
                    "Standard": (28, 24, 30, 12, "2026-02-22", "2026-02-25"),
                    "Accelerated": (22, 16, avail, 16, "2026-02-22", "2026-02-25"),
                }
            elif "New York" in notes:
                variants = {"New York": (50, 15, 34, 18, "2026-01-28", "2026-01-31")}
            else:
                variants = {
                    "London": (
                        46,
                        19,
                        24,
                        21,
                        re.search(r"begins ([\d-]+)", notes)[1],
                        "2026-12-13",
                    )
                }
            feasible = []
            for test in [proposal] + proposal.get("alternatives", []):
                price_total, n, avail, daily, start, end = variants[test["slot"]]
                result = date.fromisoformat(start) + timedelta(days=ceil(n / daily) + 2)
                check(
                    test["result_date"] == str(result)
                    and test["fits_deadline"] is (str(result) <= end)
                    and test["booking_decision_deadline"]
                    == packet["request"]["decision_deadline"]
                    and test["fits_booking_decision"]
                    is (str(result) <= packet["request"]["decision_deadline"])
                    and test["fits_inventory"] is (avail >= n)
                    and test["sample_per_arm"] == n
                    and test["estimated_cost_usd"] == price_total
                    and test["fits_budget"] is (price_total <= balance),
                    "test timeline",
                )
                if avail >= n and str(result) <= end and price_total <= balance:
                    feasible.append((n, test["slot"]))
            check(not feasible or proposal["slot"] == max(feasible)[1], "slot choice")
            cost = variants[proposal["slot"]][0]
        check(
            proposal["estimated_cost_usd"] == cost
            and money(proposal["available_for_test_usd"]) == balance
            and proposal["fits_budget"] is (cost <= balance),
            "test funding",
        )
