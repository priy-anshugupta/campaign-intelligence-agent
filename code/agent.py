"""Public planning boundary. No output file is involved in making a decision."""

import re
from collections import defaultdict

import fixtures
from claims import (
    decision_text,
    validate_inspection,
    validate_writer,
    verify_arithmetic,
    verify_observations,
)
from facts import compact_packet, validate_duration, validate_prose, verified_facts
from media import inspect, needs_pixels, signed_crop
from model import Answer, Inquiry, Inspection
from policy import solve
from sources import digest, evidence


def arm_links(packet):
    arms = defaultdict(list)
    for b in packet["rows"]:
        if b["reference"]:
            continue
        for t in b["ab_tests"]:
            arms[t["comparison_id"]].append(t)
    return dict(arms)


def arm_facts(links, ledger, packet):
    pieces = []
    for arm in sorted({t["arm_id"] for t in links}):
        ids = [x["delivery_id"] for x in links if x["arm_id"] == arm]
        groups = [c for c in ledger["candidates"] if set(c["deliveries"]) & set(ids)]
        if len(groups) > 1:
            pieces.append(f"{arm} split across scopes. No cross-roster pooling.")
        for c in groups:
            m = c["metric"]
            p, h = m["primary"], m["secondary"]
            value = p["value"] if p["value"] is not None else p["status"]
            status = {True: "pass", False: "fail", None: h["status"]}[h["meets_limit"]]
            rate = f"{h['value']}%" if h["value"] is not None else h["status"]
            bound = (
                f" Range {h['best_pct']}–{h['worst_pct']}%." if "worst_pct" in h else ""
            )
            pieces.append(
                f"{arm} {','.join(c['deliveries'])} {m['ad_variant_id']}: "
                f"USD {m['spend_usd']}, {m['qualifying_outcomes'] if m['qualifying_outcomes'] is not None else p['status']} "
                f"qualifying, {p['name']} {value} {p['unit']}. "
                f"{h['name']} {h['numerator'] if h['numerator'] is not None else '?'}/{h['denominator']} "
                f"({rate}, {status}).{bound}"
            )
            for b in packet["rows"]:
                did = b["delivery"]["delivery_id"]
                if did in c["deliveries"] and b["video_segment_metrics"]:
                    windows = b["video_segment_metrics"]
                    pieces.append(
                        f"{did} played {windows[0]['segment_start_ms']}–{windows[-1]['segment_end_ms']} ms."
                    )
    return " ".join(pieces)


def pin_obligations(intent, req, ledger):
    q = req["question"]
    if ledger["tests"] or "rollout-ready" in q or "draft creative question" in q:
        intent["propose_test"] = True
    conditional = re.search(r"for (ad_\d+) only if .*?settled count of zero", q)
    if conditional:
        intent["propose_test"] = any(
            c["metric"]["ad_variant_id"] == conditional[1]
            and c["metric"]["qualifying_outcomes"] == 0
            and "outside authorized inventory" not in c["rejected"]
            for c in ledger["candidates"]
        )
    if conditional and not intent["propose_test"]:
        intent["creative_required"] = False
    if intent["propose_test"] or "peer creative" in q.lower():
        intent["creative_required"] = True


def render(packet, ledger, answer, arms, refs):
    req = packet["request"]
    candidates = ledger["candidates"]
    used = {req["case_id"], req["campaign_id"], *answer["supporting_ids"]}
    used.update(
        re.findall(
            r"\b(?:ad-limit|ad|case|scope|delivery|secondary-report|outcome-report|video-segment|ab-test)_\d+\b",
            str(answer),
        )
    )
    used.update(x["source_id"] for x in answer["creative"])
    for c in candidates:
        used.update(c["reports"])
        if c["limit_id"]:
            used.add(c["limit_id"])
    for b in packet["rows"]:
        used.update(
            [b["delivery"]["delivery_id"], b["scope"]["scope_id"], b["ad"]["ad_id"]]
        )
        used.update(x["segment_report_id"] for x in b["video_segment_metrics"])
        used.update(
            x["report_id"]
            for x in b["outcome_reports"]
            if x["stage"] == "funnel" or b["reference"]
        )
        if "zero live-mode" in req["question"]:
            used.update(
                x["report_id"]
                for x in b["secondary_reports"]
                if x["metric"] == "live_mode_misrouting_rate"
            )
    comparisons = []
    for a in answer["analyzed"]:
        cid = a["comparison_id"]
        used.add(cid)
        comparisons.append(
            dict(
                a,
                status="analyzed",
                arms=sorted({x["arm_id"] for x in arms[cid]}),
                finding=arm_facts(arms[cid], ledger, packet) + " " + a["finding"],
            )
        )
    if answer["proposal"]:
        proposed = dict(answer["proposal"], status="proposed", comparison_id=None)
        if ledger["tests"]:
            proposed.update(ledger["tests"][0])
            if len(ledger["tests"]) > 1:
                proposed["alternatives"] = ledger["tests"][1:]
        comparisons.append(proposed)
    rationale = answer["rationale"].strip()
    if not rationale:
        raise ValueError("Missing rationale")
    return {
        "case_id": req["case_id"],
        "allocations_json": ledger["allocations"],
        "unallocated_budget_usd": ledger["remaining"],
        "decision_metrics_json": [
            c["metric"]
            for c in candidates
            if "outside authorized inventory" not in c["rejected"]
        ],
        "creative_recommendations_json": answer["creative"],
        "comparisons_json": comparisons,
        "evidence_refs_json": [
            {"source_id": k, "detail": refs[k]} for k in sorted(used)
        ],
        "rationale": decision_text(req, ledger) + " " + rationale,
    }


def binding_rule(packet, b):
    """Only explicit constraints can make an inspection a veto over reported outcomes."""
    reason = (b["limit"] or {}).get("reason", "")
    if signed_crop(packet, b) and "only cleared render" not in reason:
        return packet["request"]["question"]
    if re.search(
        r"trafficking handoff|placement sign-off|cleared render|creative names|caption-only|"
        r"artwork|video clearance|inventory is signed|talent window|pickup card|"
        r"must show|exactly one image|use a single served|silent graphic|caption to ask|"
        r"body copy|visible in|must display|must visibly|placement requires",
        reason,
        re.IGNORECASE,
    ):
        return reason
    question = packet["request"]["question"]
    if re.search(
        r"storefront|body copy|language (?:rule|requirement)|placement review|"
        r"must (?:show|depict|contain|include)|only (?:approve|fund) .*?(?:show|image)|"
        r"fit placement|signed production|placement handoff|creative restriction",
        question,
        re.IGNORECASE,
    ):
        return question
    return ""


def check_claims(text, rules):
    if not rules and re.search(
        r"(?:clearance|approval) (?:is |was |has been )?(?:withheld|denied|missing|required|granted)|"
        r"lacks? (?:creative )?approval|(?:not |un)approved (?:for|creative)|"
        r"(?:creative|placement) (?:is |was )?(?:cleared|rejected|disqualified)",
        text,
        re.IGNORECASE,
    ):
        raise ValueError(
            "No binding creative rule. Remove unsupported clearance or approval claims."
        )


def capacity_note(packet):
    return {
        b["limit"]["limit_id"]: {
            "units_not_dollars": b["limit"]["remaining_capacity"],
            "additional_usd_ceiling": b["limit"]["max_spend_usd"],
            "rule": "Only zero capacity closes inventory. Do not convert positive capacity to USD.",
        }
        for b in packet["rows"]
        if b["limit"] and b["limit"]["remaining_capacity"] is not None
    }


def validate_capacity(packet, text):
    for cap in capacity_note(packet).values():
        n = cap["units_not_dollars"]
        if (
            n
            and n != cap["additional_usd_ceiling"]
            and re.search(
                rf"(?:\$|USD\s*){n}(?:\.00)?\b.{{0,16}}(?:remaining )?capacity|"
                rf"(?:remaining )?capacity (?:is |of |at )?(?:\$|USD\s*){n}\b",
                text,
                re.IGNORECASE,
            )
        ):
            raise ValueError(
                "Capacity counts are not USD. Use the signed additional USD cap."
            )


def plan_case(req, archive, client):
    client.calls = []
    client.case_id = req["case_id"]
    packet = archive.retrieve(req)
    refs = evidence(packet)
    arms = arm_links(packet)
    eligible = {
        b["delivery"]["delivery_id"]
        for b in packet["rows"]
        if not b["reference"] and b["scope"]["eligible"]
    }
    deliveries = {b["delivery"]["delivery_id"] for b in packet["rows"]}
    ads = {b["ad"]["ad_id"] for b in packet["rows"]}

    def validate_ids(data):
        if not set(data["inspect_deliveries"]) <= deliveries:
            raise ValueError("Inspect only delivery IDs from this packet.")

    rules = {
        b["delivery"]["delivery_id"]: rule
        for b in packet["rows"]
        if (rule := binding_rule(packet, b))
        and b["delivery"]["delivery_id"] in eligible
    }
    brief = {
        "request": req,
        "brief": packet["brief"],
        "available_deliveries": sorted(deliveries),
        "limits": [b["limit"] for b in packet["rows"] if b["limit"]],
    }
    intent = client.ask(
        Inquiry, brief, lambda: fixtures.inquiry(packet), validate=validate_ids
    )
    intent["inspect_deliveries"] = sorted(
        set(intent["inspect_deliveries"]) | set(rules)
    )
    frames, images = inspect(packet, intent["inspect_deliveries"])
    frame_index = [
        {
            "delivery_id": f["delivery_id"],
            "time_ms": f["time_ms"],
            "frame": f["frame_sha256"][:12],
            "purpose": f["purpose"],
        }
        for f in frames
    ]
    context = {
        "evidence": compact_packet(packet),
        "inquiry": intent,
        "frames": frame_index,
        "citation_ids": sorted(refs),
    }
    if capacity_note(packet):
        context["capacity_units"] = capacity_note(packet)
    checks = []

    def validate_checks(data):
        records = data["checks"]
        if (
            len(records) != len(eligible)
            or {x["delivery_id"] for x in records} != eligible
        ):
            raise ValueError(
                "Supply exactly one check per eligible delivery: "
                + ", ".join(sorted(eligible))
            )
        for x in records:
            if not client.offline:
                validate_duration(rules.get(x["delivery_id"], ""), x)
                validate_inspection(rules.get(x["delivery_id"], ""), x, packet)
            if not x["approved"] and x["delivery_id"] not in rules:
                raise ValueError(
                    "Only veto IDs with explicit binding_rules. Others must be true."
                )
            if x["frame_ms"] is not None and not any(
                f["delivery_id"] == x["delivery_id"] and f["time_ms"] == x["frame_ms"]
                for f in frames
            ):
                raise ValueError(
                    "Frame time must exactly match a supplied timestamp for this delivery."
                )

    if frames or rules or needs_pixels(packet) or client.offline:
        view = {
            "check_ids": sorted(eligible),
            "binding_rules": rules,
            "request": req,
            "frames": frame_index,
            "units": [
                {
                    "id": b["delivery"]["delivery_id"],
                    "ad": b["ad"],
                    "scope": b["scope"],
                    "qualifying_event": [
                        o["event"]
                        for o in b["outcome_reports"]
                        if o["stage"] == "outcome"
                    ],
                    "windows": [
                        (s["segment_start_ms"], s["segment_end_ms"])
                        for s in b["video_segment_metrics"]
                    ],
                }
                for b in packet["rows"]
                if b["delivery"]["delivery_id"] in eligible
            ],
        }
        checks = client.ask(
            Inspection,
            view,
            lambda: fixtures.inspection(packet, frames),
            images,
            validate_checks,
        )["checks"]
    denied = {x["delivery_id"] for x in checks if not x["approved"]}
    ledger = solve(packet, denied)
    if any(c.get("uncertain") for c in checks):
        ledger["uncertain_deliveries"] = [
            c["delivery_id"] for c in checks if c.get("uncertain")
        ]
    intent = dict(intent)
    pin_obligations(intent, req, ledger)
    facts = verified_facts(packet, ledger, rules)
    from fractions import Fraction

    rates = []
    for candidate in ledger["candidates"]:
        m = candidate["metric"]
        count, spend = m["qualifying_outcomes"], m["spend_usd"]
        if count is not None and spend:
            rates.append(
                {
                    "ad": m["ad_variant_id"],
                    "scope": m["scope"]["scope_id"],
                    "outcomes_per_100_usd": float(
                        round(100 * Fraction(str(count)) / Fraction(str(spend)), 2)
                    ),
                    "usd_per_outcome": float(
                        round(Fraction(str(spend)) / Fraction(str(count)), 2)
                    )
                    if count
                    else None,
                }
            )
    context.update(
        historical_rates=rates,
        verified_facts={
            **{k: v for k, v in facts.items() if k != "placement_excluded_ads"},
            "analyst_holds_not_formal_exclusions": facts["placement_excluded_ads"],
        },
        inquiry={
            k: intent[k] for k in ("propose_test", "creative_required", "obligations")
        },
        compatibility_assessments=checks,
        plan={
            **ledger,
            "candidates": [
                {
                    k: v
                    for k, v in c.items()
                    if k not in ("yield_ratio", "region", "reports")
                }
                for c in ledger["candidates"]
            ],
        },
        comparison_ids=list(arms),
        rendered_booking=decision_text(req, ledger),
    )

    def validate_answer(data):
        verify_observations(data, frames)
        verify_arithmetic(data, packet, ledger)
        if not client.offline:
            validate_prose(facts, data)
            validate_writer(packet, ledger, data)
        check_claims(str(data), rules)
        validate_capacity(packet, data["rationale"])
        if not data["rationale"].strip():
            raise ValueError("Provide rationale.")
        if bool(data["proposal"]) != intent["propose_test"]:
            raise ValueError("Follow the propose_test field exactly.")
        if intent["creative_required"] and not data["creative"]:
            raise ValueError("Supply at least one creative recommendation.")
        if any(
            x["ad_variant_id"] is not None and x["ad_variant_id"] not in ads
            for x in data["creative"]
        ):
            raise ValueError("Use a supplied ad ID or null.")
        ids = set(data["supporting_ids"]) | {x["source_id"] for x in data["creative"]}
        ids.update(
            re.findall(
                r"\b(?:ad-limit|ad|case|scope|delivery|secondary-report|outcome-report|video-segment|ab-test)_\d+\b",
                str(data),
            )
        )
        if not ids <= refs.keys():
            raise ValueError(
                "Omit unverified identifiers: " + str(sorted(ids - refs.keys()))
            )
        if sorted(x["comparison_id"] for x in data["analyzed"]) != sorted(arms):
            raise ValueError("Analyze exactly these comparisons: " + str(list(arms)))
        if data["proposal"] and len(data["proposal"]["arms"]) != 2:
            raise ValueError("A proposed test needs two arms.")
        for item in [
            *data["analyzed"],
            *([data["proposal"]] if data["proposal"] else []),
        ]:
            if not item["varied"] or not item["held_fixed"]:
                raise ValueError(
                    "Describe actual changes and controls, including unknowns explicitly."
                )
        if "CTA changed" in str(packet["rows"]):
            for comparison in data["analyzed"]:
                if not re.search(
                    r"CTA|button|call.to.action|learn more",
                    str(comparison),
                    re.IGNORECASE,
                ):
                    raise ValueError(
                        "Explicitly address the CTA change in the comparison."
                    )
        for item in data["creative"]:
            sid = item["source_id"]
            if sid.startswith("video-segment_"):
                ad, segment = next(
                    (b["ad"]["ad_id"], s)
                    for b in packet["rows"]
                    for s in b["video_segment_metrics"]
                    if s["segment_report_id"] == sid
                )
                if item["ad_variant_id"] not in (None, ad):
                    raise ValueError(
                        "Match the recommended ad to the cited video segment."
                    )
                stamp = re.search(r"(\d+):(\d+(?:\.\d+)?)", item["reference"])
                if stamp:
                    point = round((int(stamp[1]) * 60 + float(stamp[2])) * 1000)
                    if (
                        not segment["segment_start_ms"]
                        <= point
                        < segment["segment_end_ms"]
                    ):
                        raise ValueError(
                            "First timestamp must be inside the cited segment."
                        )
            if not all(
                item[field].strip()
                for field in ("element", "proposed_change", "reference")
            ):
                raise ValueError("All creative fields require grounded text.")

    def write(revision=None):
        request = (
            dict(
                context,
                revision={
                    "review": revision["review"],
                    "previous_draft": {
                        k: v
                        for k, v in revision["plan"].items()
                        if k
                        in (
                            "rationale",
                            "creative_recommendations_json",
                            "comparisons_json",
                        )
                    },
                },
            )
            if revision
            else context
        )
        answer = client.ask(
            Answer,
            request,
            lambda: fixtures.answer(packet, ledger, intent, arms),
            images,
            validate_answer,
        )
        return render(packet, ledger, answer, arms, refs)

    if not client.offline and ledger.get("uncertain_deliveries"):
        context["binding_decision"] = {
            "unverified_no_booking": [c for c in checks if c.get("uncertain")],
            "allowed_allocations_only": facts["funded"],
            "instructions": "Do not contradict these inventory holds even during revision. Explain why a near match is inconclusive. Say what to verify. Do not require new funds for verification. A no-booking plan must not choose an ad.",
        }
    plan = write()
    trace = {
        "case_id": req["case_id"],
        "mode": "mock" if client.offline else "live",
        "events": [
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
        "packet": packet,
        "frames": frames,
        "intent": intent,
        "checks": checks,
        "ledger": ledger,
        "verified_facts": facts,
        "calls": client.calls,
        "plan_digest": digest(plan),
    }
    return plan, trace, write
