"""Offline Responses API doubles, isolated from the worked CSV and never used for live answers."""

import re

from media import needs_pixels


def inquiry(packet):
    q = packet["request"]["question"]
    test = bool(
        re.search(
            r"opening-shot|opening edit|follow-up|future test|propose|testable sentence|"
            r"test slot|draft creative|controlled test|experiment|isolate the framing|"
            r"delivery-message|comparison if|propose one|readout|verify the comparison",
            q,
            re.IGNORECASE,
        )
    )
    return {
        "obligations": [q],
        "inspect_deliveries": [],
        "propose_test": test,
        "creative_required": test or needs_pixels(packet),
        "restrictions": ["Offline fixture"],
    }


def inspection(packet, frames):
    checks = []
    for b in packet["rows"]:
        if b["reference"] or not b["scope"]["eligible"]:
            continue
        key = b["delivery"]["delivery_id"]
        note = (b["limit"] or {}).get("reason", "")
        q = packet["request"]["question"]
        creative = b["ad"]
        path = creative["media_path"]
        evidence = "Mock clearance only. Requires independent visual review."
        approved = True
        timestamp = None
        if (
            "soundgear-sisters-training" in path
            and b["video_segment_metrics"]
            and ("training-story slot" in note or "fit placement requires" in note)
        ):
            early = b["video_segment_metrics"][0]["segment_start_ms"] < 5000
            approved = early == ("training-story slot" in note)
            evidence = (
                "Runner and training caption" if early else "Blue ear clip in profile"
            )
            times = [x["time_ms"] for x in frames if x["delivery_id"] == key]
            timestamp = min(times, key=lambda x: abs(x - (1900 if early else 33500)))
        elif "both matcha presentations" in note or "single served cocoa" in note:
            matcha = "-02.jpg" in path
            approved = matcha == ("both matcha presentations" in note)
            evidence = "Two matcha drinks" if matcha else "One oolong cup"
        elif "storefront image must run in full" in q:
            approved, evidence = False, "Conflicting Sambhajinagar address"
        elif "caption-only placement" in note:
            approved = not path
        elif "Seattle mobile video clearance" in note:
            approved = path.endswith(".mp4")
        elif "body copy" in note and "Hyderabad" in b["scope"]["region"]:
            approved = ("English body copy" in note) == creative["ad_copy"].isascii()
        checks.append(
            {
                "delivery_id": key,
                "uncertain": False,
                "approved": approved,
                "evidence": evidence,
                "frame_ms": timestamp,
            }
        )
    return {"checks": checks}


def answer(packet, ledger, intent, arms):
    req = packet["request"]
    q = req["question"]
    analysis = []
    for cid, links in arms.items():
        analysis.append(
            {
                "comparison_id": cid,
                "varied": list(dict.fromkeys(x["changed_element"] for x in links)),
                "held_fixed": [links[0]["held_fixed"]],
                "finding": "Mock interpretation. Attribute only the package as tested unless isolated.",
            }
        )
    creative = []
    ad = next((x["ad_variant_id"] for x in ledger["allocations"]), None)
    source = ad or req["case_id"]
    reference, change = (
        "Current placement copy",
        "Test one clearer qualification sentence.",
    )
    if "opening-shot" in q or "pickup-time selector" in q:
        selector = "pickup-time selector" in q
        ad = next(
            b["ad"]["ad_id"] for b in packet["rows"] if b["video_segment_metrics"]
        )
        segment = next(
            x
            for b in packet["rows"]
            for x in b["video_segment_metrics"]
            if x["segment_start_ms"] == (4000 if selector else 3000)
        )
        source = segment["segment_report_id"]
        reference = (
            "00:04–00:07.8 pickup selector"
            if selector
            else "00:03–00:04 Order ahead in the app"
        )
        change = "Move this shot to the opening."
    elif "cup framing" in q:
        reference, change = (
            "One oolong cup",
            "Compare one versus two cups with flavor unchanged.",
        )
    elif "Meesho" in q:
        source = next(
            b["ad"]["ad_id"]
            for b in packet["rows"]
            if "Free Delivery" in b["ad"]["ad_copy"]
        )
        reference, change = (
            "Free Delivery",
            "Isolate the delivery message without the peer discount.",
        )
    elif "starter tests" in q:
        change = "Run the starter tests before submitting your change."
    if intent["creative_required"]:
        creative.append(
            {
                "ad_variant_id": ad,
                "source_id": source,
                "element": "message or framing",
                "proposed_change": change,
                "reference": reference,
            }
        )
    proposal = None
    if intent["propose_test"]:
        proposal = {
            "arms": ["Current", change],
            "varied": [change],
            "held_fixed": ["audience", "placement", "offer", "budget", "CTA", "dates"],
            "decision_rule": f"Switch after settlement if {req['objective']} improves and "
            f"{req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%.",
        }
    return {
        "rationale": "Offline mock. Check language and visual interpretation before use.",
        "creative": creative,
        "analyzed": analysis,
        "proposal": proposal,
        "supporting_ids": [req["case_id"]],
    }
