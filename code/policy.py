"""Exact arithmetic for the published booking types. No access to worked answers."""

import re
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction


def num(x):
    return Fraction(str(x))


def display(x):
    return None if x is None else float(round(x, 2))


def by_pair(packet):
    grouped = defaultdict(list)
    for b in packet["rows"]:
        if not b["reference"]:
            grouped[(b["scope"]["scope_id"], b["ad"]["ad_id"])].append(b)
    return grouped


def snapshot(b, req):
    outs = [
        x
        for x in b["outcome_reports"]
        if x["stage"] == "outcome"
        and x["event"] == req["success_event"]
        and not re.search(
            "placeholder|operational dashboard",
            x["measurement_definition"] or "",
            re.IGNORECASE,
        )
    ]
    audits = [
        x for x in b["secondary_reports"] if x["metric"] == req["secondary_metric"]
    ]
    return outs[-1] if outs else {}, audits[-1] if audits else {}


def maturity(x, field, cutoff):
    if not x:
        return "unavailable"
    if (x.get("settles_on") or "") > cutoff or x[field] is None:
        return "pending" if x.get("settles_on") else "unavailable"
    if "incomplete window" in (x.get("measurement_definition") or "").lower():
        return "partial_window"
    if field == "numerator" and not x["denominator"]:
        return "unavailable"
    return "confirmed"


def unit_value(req, ad, note):
    if req["outcome_value_usd"]:
        return num(req["outcome_value_usd"])
    q = req["question"]
    terms = re.search(r"published and effective on ([\d-]+) are (.+?)\. ", q)
    if terms and terms[1] <= req["as_of"]:
        values = {
            k: num(v)
            for v, k in re.findall(
                r"\$([\d.]+)(?: per qualifying unit)? for (ad_\d+)", terms[2]
            )
        }
        return values.get(ad)
    value = re.search(r"Contribution is \$([\d.]+) per", note)
    if value:
        return num(value[1]) - num(req["incentive_cost_usd"] or 0)


def shared_caps(req):
    q = req["question"]
    groups = []
    for match in re.finditer(
        r"shared cap covers (ad_\d+) and (ad_\d+) together\.", q, re.IGNORECASE
    ):
        updates = re.findall(
            r"shared cap published and effective on ([\d-]+) (?:was|is) \$([\d]+)",
            q,
            re.IGNORECASE,
        )
        applicable = [(dt, int(v)) for dt, v in updates if dt <= req["as_of"]]
        if not applicable:
            raise ValueError("Missing active shared cap")
        dt, cap = max(applicable)
        groups.append({"ads": list(match.groups()), "effective": dt, "ceiling": cap})
    return groups


def candidate(req, rows, denied):
    first = rows[0]
    s, a, lim = first["scope"], first["ad"], first["limit"] or {}
    ad = a["ad_id"]
    q, cutoff = req["question"], req["as_of"]
    reports = [snapshot(b, req) for b in rows]
    ds = [b["delivery"]["delivery_id"] for b in rows]
    total = sum(num(b["delivery"]["spend_usd"]) for b in rows)
    statuses = [maturity(o, "count", cutoff) for o, h in reports]
    audits = [maturity(h, "numerator", cutoff) for o, h in reports]
    primary_state = next((t for t in statuses if t != "confirmed"), "confirmed")
    quality_state = next((t for t in audits if t != "confirmed"), "confirmed")
    count = (
        sum(o["count"] for o, h in reports) if primary_state == "confirmed" else None
    )
    numerator = (
        sum(h["numerator"] for o, h in reports)
        if quality_state == "confirmed"
        else None
    )
    denominator = sum(h.get("denominator") or 0 for o, h in reports) or None
    rate = (
        Fraction(100 * numerator, denominator)
        if numerator is not None and denominator
        else None
    )
    op, threshold = req["secondary_operator"], num(req["secondary_limit_pct"])
    ok = (
        None
        if rate is None
        else (rate <= threshold if op == "<=" else rate >= threshold)
    )
    secondary = {
        "name": req["secondary_metric"],
        "value": display(rate),
        "unit": "percent",
        "status": quality_state,
        "numerator": numerator,
        "denominator": denominator,
        "operator": op,
        "limit": float(threshold),
        "meets_limit": ok,
    }
    bounds = re.search(
        r"fixed (\d+)-checkout cohort: (\d+) .*?records (\d+) misroutes", q
    )
    if (
        bounds
        and quality_state == "pending"
        and "worst-case" in q
        and "at most one misroute" in q
    ):
        n, reviewed, k = map(int, bounds.groups())
        if n != denominator or op != "<=" or not 0 <= k <= reviewed <= n:
            raise ValueError("Unverified audit bound")
        tolerance = int(n * threshold // 100) - k
        ok = tolerance >= n - reviewed
        secondary.update(
            best_pct=100 * k / n,
            worst_pct=100 * (k + n - reviewed) / n,
            tolerable_additional=max(0, min(n - reviewed, tolerance)),
            meets_limit=True if ok else None,
            worst_case_authorized=ok,
        )
    obj = req["objective"]
    budget = num(req["budget_usd"])
    price = num(lim.get("max_spend_usd", budget))
    ceiling = min(
        budget,
        price,
        num(s["max_spend_usd"]) if s["max_spend_usd"] is not None else budget,
    )
    note = lim.get("reason", "")
    block = (
        "No partial blocks" in q
        or "full-budget alternatives" in q
        or "one more $" in q
        and obj == "net_value"
    )
    projected = "No partial blocks" in q or "full-budget alternatives" in q
    credit = unit_value(req, ad, note) if obj == "net_value" else None
    primary = {
        "name": obj,
        "unit": "count" if obj == "max_confirmed_outcomes" else "USD",
    }
    value = None
    score = 0
    if count is not None and total > 0:
        units = price * count // total if projected else count
        basis = price if projected else total
        if projected:
            primary.update(projected_outcomes=units, reservation_usd=display(price))
        if obj == "cost_per_outcome":
            value = total / count if count else None
            score = count / total
        elif obj == "max_confirmed_outcomes":
            value = units
            score = units if projected else units / total
        elif credit is not None:
            value = units * credit - basis
            score = value if projected else value / total
            primary.update(net_unit_usd=display(credit))
            if not projected:
                primary["net_per_spend_usd"] = display(score)
    if primary_state == "confirmed":
        primary_state = (
            "unavailable"
            if value is None
            else ("projected" if projected else "confirmed")
        )
    primary.update(value=display(value), status=primary_state)
    reasons = []
    if "Require zero live-mode misroutes" in q:
        review = [
            h
            for h in first["secondary_reports"]
            if h["metric"] == "live_mode_misrouting_rate"
        ]
        if (
            not review
            or review[-1]["numerator"] != 0
            or maturity(review[-1], "numerator", cutoff) != "confirmed"
        ):
            reasons.append("live-mode audit not clean")
        secondary["live_mode_review"] = review[-1] if review else None
    if (
        s["eligible"] != 1
        or a["ad_source"] != "campaign"
        or a["campaign_id"] != req["campaign_id"]
    ):
        reasons.append("outside authorized inventory")
    if any(d in denied for d in ds):
        reasons.append("creative or placement restriction")
    if ceiling <= 0 or lim.get("remaining_capacity") == 0:
        reasons.append("closed capacity")
    if block and price > ceiling:
        reasons.append("incomplete block")
    minimum = re.search(r"at least (\d+) confirmed outcomes", q)
    if minimum and (count or 0) < int(minimum[1]):
        reasons.append("below minimum confirmed count")
    if score <= 0:
        reasons.append("no positive supported yield")
    if ok is not True:
        reasons.append("quality " + ("failed" if ok is False else quality_state))
    if len(rows) > 1:
        arms = {(t["comparison_id"], t["arm_id"]) for b in rows for t in b["ab_tests"]}
        if (
            len(arms) != 1
            or any(not b["ab_tests"] for b in rows)
            or len({h.get("window_days") for o, h in reports}) > 1
        ):
            reasons.append("pooling unsupported")
    metric = {
        "ad_variant_id": ad,
        "scope": {"scope_id": s["scope_id"]},
        "spend_usd": display(total),
        "qualifying_outcomes": count,
        "primary": primary,
        "secondary": secondary,
    }
    sources = [x["report_id"] for pair in reports for x in pair if x]
    return {
        "metric": metric,
        "deliveries": ds,
        "reports": sources,
        "rejected": reasons,
        "limit_id": lim.get("limit_id"),
        "ceiling": display(ceiling),
        "block": block,
        "yield_ratio": str(score),
        "region": s["region"],
        "due": sorted(
            {x["settles_on"] for pair in reports for x in pair if x.get("settles_on")}
        ),
    }


def booking(c, amount):
    m = c["metric"]
    return {
        "ad_variant_id": m["ad_variant_id"],
        "scope": m["scope"],
        "allocation_usd": display(amount),
    }


def fixed_options(req, candidates):
    """Parse the signed standalone and overlapping bundle vectors from their terms."""
    q = req["question"]
    standalone = re.findall(
        r"spend \$(\d+) on (ad_\d+) in (\w+) for (\d+) qualifying orders from (\d+) installs with (\d+)",
        q,
    )
    combo = re.findall(r"\$(\d+) on (\w+) (ad_\d+) for (\d+)", q)
    audit = re.findall(r"(\d+) (?:uninstall )?from (\d+) (\w+) installs", q)
    if len(standalone) != 2 or len(combo) != 2 or len(audit) != 2:
        raise ValueError("Unsupported signed option terms")
    by_market = {region: (int(u), int(n)) for u, n, region in audit}
    choices = [
        [(ad, region, int(cost), int(count), int(u), int(n))]
        for cost, ad, region, count, n, u in standalone
    ]
    choices.append(choices[0] + choices[1])
    choices.append(
        [
            (ad, region, int(cost), int(count), *by_market[region])
            for cost, region, ad, count in combo
        ]
    )
    local = re.search(r"(\d+)% uninstall cap in every funded market", q)
    lookup = {(x["metric"]["ad_variant_id"], x["region"]): x for x in candidates}
    best, scenarios = [], []
    for options in choices:
        spend, outcomes, bad, installs = [
            sum(x[i] for x in options) for i in (2, 3, 4, 5)
        ]
        valid = (
            spend <= num(req["budget_usd"])
            and 100 * bad <= num(req["secondary_limit_pct"]) * installs
        )
        for ad, region, cost, count, u, n in options:
            c = lookup[ad, region]
            valid &= cost <= c["ceiling"] and not set(c["rejected"]) - {
                "quality failed",
                "quality pending",
                "no positive supported yield",
            }
            if local:
                valid &= 100 * u <= int(local[1]) * n
        scenarios.append(
            {
                "legs": options,
                "valid": valid,
                "orders": outcomes,
                "spend": spend,
                "uninstalls": bad,
                "installs": installs,
            }
        )
        if valid and outcomes > sum(x[3] for x in best):
            best = options
    result = []
    for ad, region, cost, count, u, n in best:
        c = lookup[ad, region]
        c["metric"]["projection"] = {
            "status": "projected",
            "orders": count,
            "uninstalls": u,
            "installs": n,
        }
        result.append(booking(c, cost))
    return result, scenarios


def solve(packet, denied):
    req = packet["request"]
    candidates = [candidate(req, rows, denied) for rows in by_pair(packet).values()]
    regions = {b["scope"]["scope_id"]: b["scope"]["region"] for b in packet["rows"]}
    for c in candidates:
        c["region"] = regions[c["metric"]["scope"]["scope_id"]]
    budget = num(req["budget_usd"])
    caps = shared_caps(req)
    scopes = {
        b["scope"]["scope_id"]: num(b["scope"]["max_spend_usd"])
        for b in packet["rows"]
        if b["scope"]["max_spend_usd"] is not None
    }
    group_room = [num(g["ceiling"]) for g in caps]
    allocations, scenarios = [], []
    # An explicit prerequisite to spending today controls the entire booking.
    # A per-option limit without this language remains local to that variant.
    global_gate = re.search(
        r"require (?:the )?.*?worst-case rate[^.]*before spending today",
        req["question"],
        re.IGNORECASE,
    )
    bounds = [
        c["metric"]["secondary"]["worst_case_authorized"]
        for c in candidates
        if "outside authorized inventory" not in c["rejected"]
        and "worst_case_authorized" in c["metric"]["secondary"]
    ]
    if global_gate and (not bounds or not all(bounds)):
        for c in candidates:
            c["rejected"].append("request-wide worst-case condition not established")
    elif "combined projected" in req["question"]:
        allocations, scenarios = fixed_options(req, candidates)
        budget -= sum(num(x["allocation_usd"]) for x in allocations)
    else:
        ranked = sorted(
            (c for c in candidates if not c["rejected"]),
            key=lambda c: (
                -Fraction(c["yield_ratio"]),
                -c["metric"]["qualifying_outcomes"],
                c["metric"]["scope"]["scope_id"],
                c["metric"]["ad_variant_id"],
            ),
        )
        for c in ranked:
            s = c["metric"]["scope"]["scope_id"]
            groups = [
                i
                for i, g in enumerate(caps)
                if c["metric"]["ad_variant_id"] in g["ads"]
            ]
            amount = min(
                [budget, scopes.get(s, budget), num(c["ceiling"])]
                + [group_room[i] for i in groups]
            )
            if amount <= 0:
                continue
            allocations.append(booking(c, amount))
            budget -= amount
            if s in scopes:
                scopes[s] -= amount
            for i in groups:
                group_room[i] -= amount
            if c["block"]:
                break
    return {
        "candidates": candidates,
        "allocations": allocations,
        "remaining": display(budget),
        "shared": caps,
        "scenarios": scenarios,
        "tests": quotes(packet, budget),
        "diagnostics": diagnostics(packet, candidates, allocations),
    }


def diagnostics(packet, candidates, allocations):
    """Give the writer checkable counterfactuals without changing any authorization."""
    rows = {b["delivery"]["delivery_id"]: b for b in packet["rows"]}
    funded = {(x["scope"]["scope_id"], x["ad_variant_id"]) for x in allocations}
    combined = defaultdict(int)
    stats = {}
    for c in candidates:
        m = c["metric"]
        a = m["secondary"]
        key = (m["scope"]["scope_id"], m["ad_variant_id"])
        spend, count = num(m["spend_usd"]), m["qualifying_outcomes"]
        u, n = a["numerator"], a["denominator"]
        if "outside authorized inventory" in c["rejected"]:
            continue
        details = {}
        if n:
            floor = a["operator"] == ">="
            boundary = num(a["limit"]) * n / 100
            details["minimum_pass_count" if floor else "maximum_pass_count"] = (
                -(-boundary // 1) if floor else boundary // 1
            )
            if u is not None:
                rate = Fraction(100 * u, n)
                details["margin_pp"] = display(
                    (rate - num(a["limit"])) * (1 if floor else -1)
                )
                details["complement_pct"] = display(100 - rate)
                if 0 <= u + (-1 if floor else 1) <= n:
                    details["one_worse_same_denominator_pct"] = display(
                        rate + Fraction(-100 if floor else 100, n)
                    )
        if count is not None and spend:
            details["outcomes_per_100_usd"] = display(100 * count / spend)
            if (
                m["primary"].get("net_unit_usd")
                and m["primary"]["status"] == "confirmed"
            ):
                details["net_per_spend_usd"] = display(
                    num(m["primary"]["value"]) / spend
                )
            if key in funded and u is not None:
                for k, v in [
                    ("outcomes", count),
                    ("spend", spend),
                    ("numerator", u),
                    ("denominator", n),
                ]:
                    combined[k] += v
        for d in c["deliveries"]:
            for seg in rows[d]["video_segment_metrics"]:
                if seg["playbacks_at_start"]:
                    details[seg["segment_report_id"] + " clicks per 100 starts"] = (
                        display(
                            Fraction(100 * seg["cta_clicks"], seg["playbacks_at_start"])
                        )
                    )
        stats[",".join(c["deliveries"])] = details
    if combined["outcomes"]:
        stats["funded_historical_only"] = {
            "qualifying": combined["outcomes"],
            "spend_usd": display(combined["spend"]),
            "cost": display(combined["spend"] / combined["outcomes"]),
            "reviewed": combined["denominator"],
            "events": combined["numerator"],
        }
    return stats


def quotes(packet, balance):
    """Enumerate separately priced tests. A proposal never debits the booking ledger."""
    req = packet["request"]
    q = req["question"]
    slots = []
    for b in packet["rows"]:
        note = (b["limit"] or {}).get("reason", "")
        if "day zero" not in note:
            continue
        year = packet["request"]["as_of"][:4]

        def calendar_date(text, year=year):
            value = re.search(r"(January|February|December) (\d+)", text)
            return date(
                int(year),
                {"January": 1, "February": 2, "December": 12}[value[1]],
                int(value[2]),
            ).isoformat()

        end = calendar_date(q)
        if not re.search("two (more )?days after delivery", note):
            raise ValueError("Missing signed settlement lag")
        if "test slot is" in note or "overlay begins" in note:
            start = re.search(r"overlay begins ([\d-]+)", note)
            name = "London" if start else "New York"
            start = start[1] if start else calendar_date(note)
            media = int(re.search(r"\$(\d+) (?:for each|per) arm", note)[1])
            fee = re.search(r"setup is \$(\d+)", note)
            size = int(re.search(r"(\d+) (?:distinct|unique) eligible", note)[1])
            available = int(re.search(r"(\d+) available per arm", note)[1])
            daily = int(
                re.search(r"(\d+) (?:assigned )?per arm (?:per|each) day", note)[1]
            )
            slots.append(
                (
                    name,
                    2 * media,
                    int(fee[1]) if fee else 0,
                    start,
                    end,
                    size,
                    available,
                    daily,
                    2,
                )
            )
        elif "Accelerated costs" in note:
            for name in ("Standard", "Accelerated"):
                terms = re.search(
                    name + r" costs \$(\d+) total, needs (\d+)([^.]+)", note
                )
                available = int(re.search(r"has (\d+)", terms[3])[1])
                daily = int(re.search(r"delivers? (\d+) per arm per day", terms[3])[1])
                slots.append(
                    (
                        name,
                        int(terms[1]),
                        0,
                        calendar_date(note),
                        end,
                        int(terms[2]),
                        available,
                        daily,
                        2,
                    )
                )
        else:
            raise ValueError("Unrecognized signed timeline")
    price = re.search(r"\$(\d+)(?: of media)?(?: per arm| for each arm|-per-arm)", q)
    if price and not slots:
        fee = re.search(r"one-time \$(\d+)", q)
        slots.append(
            (
                "media",
                2 * int(price[1]),
                int(fee[1]) if fee else 0,
                None,
                None,
                0,
                0,
                0,
                0,
            )
        )
    tests = []
    for name, media, fee, start, end, size, capacity, daily, lag in slots:
        cost = media + fee
        offer = {
            "slot": name,
            "estimated_cost_usd": cost,
            "available_for_test_usd": display(balance),
            "fits_budget": balance >= cost,
            "setup_usd": fee,
            "media_total_usd": media,
            "affordable_per_arm_usd": float(max(0, (balance - fee) * 100 // 2) / 100),
            "headroom_usd": display(balance - cost),
        }
        offer["budget_basis"] = (
            "remaining rollout budget, separate trial, no commitment"
        )
        offer["price_basis"] = "minimum" if name == "media" else "signed slot terms"
        if name == "media":
            offer["minimum_per_arm_usd"] = media / 2
            offer["setup_quoted"] = bool(fee)
            if not fee:
                offer["setup_usd"] = None
        if start:
            offer["booking_decision_deadline"] = req["decision_deadline"]
            days = (size + daily - 1) // daily
            finish = date.fromisoformat(start) + timedelta(days + lag)
            offer.update(
                sample_per_arm=size,
                available_per_arm=capacity,
                fits_inventory=size <= capacity,
                start=start,
                delivery_days=days,
                review_days=lag,
                result_date=str(finish),
                fits_booking_decision=str(finish) <= req["decision_deadline"],
                fits_deadline=str(finish) <= end,
                deadline=end,
            )
        tests.append(offer)
    return sorted(
        tests,
        key=lambda t: (
            t["fits_budget"]
            and t.get("fits_inventory", True)
            and t.get("fits_deadline", True),
            t.get("sample_per_arm", 0),
        ),
        reverse=True,
    )
