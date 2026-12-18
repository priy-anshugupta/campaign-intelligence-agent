"""Build public claims from source joins, separate from model interpretation."""

import re

from policy import maturity, snapshot

DURATION = r"\b(?:throughout|continuously|continuous visibility|at all times|every frame|whole (?:clip|cut)|entire (?:video|cut|clip|window|sequence))\b"


def verified_facts(packet, ledger, rules):
    request = packet["request"]
    rows = packet["rows"]
    funded = []
    for line in ledger["allocations"]:
        sid = line["scope"]["scope_id"]
        ad = line["ad_variant_id"]
        scope = next(
            b["scope"]
            for b in rows
            if b["scope"]["scope_id"] == sid and b["ad"]["ad_id"] == ad
        )
        funded.append(
            {
                "market": scope["region"],
                "scope": sid,
                "ad": ad,
                "usd": line["allocation_usd"],
            }
        )
    identities = {}
    triggers = []
    target = re.search(
        r"for (ad_\d+) only if .*?settled count of zero",
        request["question"],
        re.IGNORECASE,
    )
    for b in rows:
        if b["reference"] or not b["scope"]["eligible"]:
            continue
        did = b["delivery"]["delivery_id"]
        ad = b["ad"]["ad_id"]
        result, secondary = snapshot(b, request)
        if b["delivery"]["ad_id"] != ad or any(
            z and z["delivery_id"] != did for z in (result, secondary)
        ):
            raise ValueError("Broken report to delivery join")
        identities[did] = {
            "ad": ad,
            "scope": b["scope"]["scope_id"],
            "outcome": result.get("report_id"),
            "quality": secondary.get("report_id"),
            "asset": "video"
            if ".mp4" in b["ad"]["media_path"].lower()
            else "still or copy",
        }
        if target and target[1] == ad:
            met = (
                maturity(result, "count", request["as_of"]) == "confirmed"
                and result["count"] == 0
            )
            triggers.append(
                {
                    "delivery": did,
                    "ad": ad,
                    "report": result.get("report_id"),
                    "confirmed_zero": met,
                    "action": "recommend follow-up test"
                    if met
                    else "no zero-triggered test",
                }
            )
    pending = [
        did
        for c in ledger["candidates"]
        if "worst_case_authorized" in c["metric"]["secondary"]
        for did in c["deliveries"]
        if did in identities
    ]
    excluded = {
        c["metric"]["ad_variant_id"]
        for c in ledger["candidates"]
        if "creative or placement restriction" in c["rejected"]
    }
    allowed = {
        c["metric"]["ad_variant_id"]
        for c in ledger["candidates"]
        if "creative or placement restriction" not in c["rejected"]
        and "outside authorized inventory" not in c["rejected"]
    }
    return {
        "placement_excluded_ads": sorted(excluded - allowed),
        "pending_bounds": pending,
        "funded": funded,
        "remaining_usd": ledger["remaining"],
        "verified_deliveries": identities,
        "mandatory_terms": {
            k: {
                "terms": v,
                "continuous_required": bool(re.search(DURATION, v, re.IGNORECASE)),
            }
            for k, v in rules.items()
        },
        "test_triggers": triggers,
    }


def validate_duration(terms, check):
    if not terms or check["approved"] or re.search(DURATION, terms, re.IGNORECASE):
        return
    if re.search(DURATION, check["evidence"], re.IGNORECASE) and not re.search(
        r"(?:not required|need not|does not require|no requirement)",
        check["evidence"],
        re.IGNORECASE,
    ):
        raise ValueError(
            "Do not veto based on duration or other scenes. Look for one matching sequence within playback. Mark uncertain only if the cue itself cannot be verified."
        )


def validate_prose(facts, answer):
    rationale = answer["rationale"]
    prose = " ".join(
        [rationale]
        + [a["finding"] for a in answer["analyzed"]]
        + [
            c.get("reference", "") + " " + c.get("element", "")
            for c in answer["creative"]
        ]
    )
    sentences = re.split(r"(?<=[.!?])\s+|\n", prose)
    for ad in facts["placement_excluded_ads"]:
        for clause in sentences:
            if re.search(
                r"\b"
                + re.escape(ad)
                + r"\b(?:\s+is|\s+remains|\s+looks|\s+can)\s+(?:the |a |an )?(?:only )?(?:placement.compatible|compatible|rollout.ready|eligible to run|go live|run today|approved|suitable)",
                clause,
                re.IGNORECASE,
            ):
                raise ValueError(
                    "Do not call a vetoed creative rollout-ready. Explain the unresolved placement requirement and distinguish future alternatives."
                )
    for clause in sentences:
        duration_claim = re.sub(
            r",\s*not continuously[.!?]?$", "", clause, flags=re.IGNORECASE
        )
        if facts["mandatory_terms"] and re.search(
            DURATION, duration_claim, re.IGNORECASE
        ):
            relevant = [
                v for k, v in facts["mandatory_terms"].items() if k in clause
            ] or list(facts["mandatory_terms"].values())
            if (
                not all(v["continuous_required"] for v in relevant)
                and re.search(
                    r"require|must|mandatory|needs? to|only if|condition|disqualif|cannot run",
                    clause,
                    re.IGNORECASE,
                )
                and not re.search(
                    r"(?:not|never|doesn.t) (?:require|mandatory|required)|need not",
                    clause,
                    re.IGNORECASE,
                )
            ):
                raise ValueError(
                    "Do not invent a continuous visibility condition. Judge cue presence within playback."
                )
        for line in facts["funded"]:
            name = (
                "(?:" + re.escape(line["market"]) + "|" + re.escape(line["scope"]) + ")"
            )
            if not re.search(name, clause, re.IGNORECASE):
                continue
            if re.search(
                r"(?:do not|cannot|can't|do[n’']t|not to|avoid|defer|withhold|postpone|hold off|decline to) (?:book|fund|allocate|spend|commit|release|run)?\s*(?:the |in |to )*"
                + name
                + r"(?:\s+(?:line|spend|market|placement|inventory|yet|until)|[.,:;]|$)",
                clause,
                re.IGNORECASE,
            ) or re.search(
                r"(?:confirm|obtain|await|pending|requires?|need[s]?) (?:separate |additional |placement |formal )*approval.{0,70}"
                + name
                + "|"
                + name
                + r".{0,75}(?:pending|needs?|requires?|until) (?:separate |additional |placement |formal )*approval",
                clause,
                re.IGNORECASE,
            ):
                raise ValueError(
                    "Do not withhold or add approval requirements to a funded market. Honor each verified allocation."
                )
        if (
            re.search(
                r"(?:delivery|arm|identity|mapping|linkage|which ad|which variant)",
                clause,
                re.IGNORECASE,
            )
            and re.search(
                r"cannot (?:be )?(?:independently )?(?:verify|verified|identify|identified|establish|established|confirm|confirmed)|unverified|unknown|uncertain|no way to verify",
                clause,
                re.IGNORECASE,
            )
            and (
                re.search(
                    r"identity|which (?:delivery|ad|arm|variant)|(?:delivery|arm) (?:is |cannot be |was )?(?:unverified|unknown|uncertain|cannot|not verified)|verify (?:the )?(?:\w+ )?delivery\b",
                    clause,
                    re.IGNORECASE,
                )
                and facts["verified_deliveries"]
            )
        ):
            raise ValueError(
                "Delivery identity is verified. Cite its report, delivery and ad. Distinguish request-only counts."
            )
    for did in facts["pending_bounds"]:
        identity = facts["verified_deliveries"][did]
        if not all(
            k and k in rationale for k in (did, identity["ad"], identity["quality"])
        ):
            raise ValueError(
                "Name the exact pending report, delivery and ad in the rationale."
            )
    for trigger in facts["test_triggers"]:
        if trigger["confirmed_zero"] and (
            not answer.get("proposal")
            or not re.search(r"\b(?:zero|0)\b", rationale, re.IGNORECASE)
            or not re.search(
                r"(?:trigger|condition|prerequisite|criterion|requirement|threshold|gate).{0,28}\b(?:met|satisfied|fulfilled|passed)\b|(?:meets?|satisfies|fulfills?) (?:the )?.{0,30}(?:condition|trigger|prerequisite|criterion|requirement)|(?:trigger|qualif)(?:s|ies|es|ied) (?:the |a |for )",
                rationale,
                re.IGNORECASE,
            )
            or re.search(
                r"(?:trigger|condition|prerequisite).{0,18}(?:not met|unmet|not satisfied)|only consider|supports considering",
                rationale,
                re.IGNORECASE,
            )
        ):
            raise ValueError(
                "Say explicitly that the final reconciled zero meets the test trigger and recommend the separate follow-up now."
            )


def compact_packet(packet):
    """Deduplicate source entities, retaining histories and foreign keys for review."""
    rows = []
    lookup = {}
    for b in packet["rows"]:
        for field, key in (
            ("ad", "ad_id"),
            ("scope", "scope_id"),
            ("limit", "limit_id"),
        ):
            if b[field]:
                lookup[b[field][key]] = b[field]
        row = {
            k: v for k, v in b.items() if k not in ("ad", "scope", "limit") and v != []
        }
        if b["limit"]:
            row["limit_id"] = b["limit"]["limit_id"]
        rows.append(row)
    return {
        "request": packet["request"],
        "brief": packet["brief"],
        "entities": lookup,
        "rows": rows,
    }
