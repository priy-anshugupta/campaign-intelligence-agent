"""Cross-check explanation text against the numeric and source records before publication."""

import re
from datetime import date, timedelta
from fractions import Fraction


def decision_text(req, ledger):
    """Only the calculator writes dollar allocations, balances and test terms."""
    lines = ledger["allocations"]
    markets = {
        c["metric"]["scope"]["scope_id"]: c["region"]
        for c in ledger["candidates"]
        if "region" in c
    }
    amounts = ", ".join(
        f"{a['ad_variant_id']} in {markets.get(a['scope']['scope_id'], '')} ({a['scope']['scope_id']}) USD {a['allocation_usd']:g}"
        for a in lines
    )
    timing = ""
    if re.search(r"\btomorrow\b", req["question"], re.IGNORECASE):
        timing = " for " + str(date.fromisoformat(req["as_of"]) + timedelta(days=1))
    statement = f"Recommended rollout{timing} — {amounts or 'no booking'}. USD {ledger['remaining']:g} unallocated."
    for c in ledger["candidates"]:
        metric = c["metric"]
        bound = metric["secondary"]
        if (
            "worst_case_authorized" in bound
            and "outside authorized inventory" not in c["rejected"]
        ):
            statement += f" {metric['ad_variant_id']} pending range {bound['best_pct']:g}% to {bound['worst_pct']:g}%. Up to {bound['tolerable_additional']} additional errors fit the limit."
    for did in ledger.get("uncertain_deliveries", []):
        statement += f" Withhold new spend on the version shown in {did} until placement compatibility is verified."
    for cap in ledger["shared"]:
        statement += (
            f" Shared cap effective {cap['effective']} is USD {cap['ceiling']:g}."
        )
    if ledger["tests"]:
        test = ledger["tests"][0]
        amount = test["estimated_cost_usd"]
        difference = test["headroom_usd"]
        kind = "minimum" if test["price_basis"] == "minimum" else "quoted cost"
        statement += (
            f" Separate test {kind} USD {amount:g}, "
            f"USD {abs(difference):g} {'shortfall' if difference < 0 else 'headroom'} against the balance."
        )
        if test.get("setup_quoted") is False:
            statement += " No setup fee was quoted."
        if "result_date" in test:
            statement += (
                f" Readout {test['result_date']} {'meets' if test['fits_deadline'] else 'misses'} "
                f"the {test['deadline']} result target and "
                f"{'meets' if test['fits_booking_decision'] else 'misses'} "
                f"the {test['booking_decision_deadline']} booking decision."
            )
    return statement


def validate_writer(packet, ledger, answer):
    """Reject specific unsafe claims. Free-text checks complement independent semantic review."""
    q = packet["request"]["question"]
    rationale = answer["rationale"]
    if ledger.get("uncertain_deliveries") and not ledger["allocations"]:
        if re.search(
            r"\b(?:choose|fund|book|run|reserve|use) ad_\d+[:.]|candidate eligible for this placement|meets the placement requirement|(?:both|together,? these) support the required",
            rationale,
            re.IGNORECASE,
        ):
            raise ValueError(
                "No ad has verified compatibility. Do not recommend any existing unit. Explain the precise unresolved visual or semantic condition and conditional edit."
            )
        if not answer.get("proposal") and re.search(
            r"fresh approval and funding|new funding|fresh funding",
            rationale,
            re.IGNORECASE,
        ):
            raise ValueError(
                "No extra funding or approval step for resolving ambiguity. Describe only the signed condition and hold."
            )
    if re.search(
        r"(?:caption and destination|destination) (?:remain|remains|is|are) unchanged",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Say to keep the destination unchanged, not that its identity was verified."
        )
    if "supplied placement exclusion" in rationale.casefold():
        raise ValueError(
            "Distinguish the analyst hold from the supplied compatibility condition."
        )
    if ledger.get("uncertain_deliveries") and re.search(
        r"(?:explicitly|listed as|recorded as|formally|verified) (?:placement[- ]?)?(?:exclud|exclusion)|excluded by placement terms",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Describe compatibility not yet proven, not a formal exclusion. Identify the closest candidate and how to verify or correct it."
        )
    if packet["request"].get("objective") == "cost_per_outcome" and re.search(
        r"maximize[- ]outcomes objective|objective is (?:to )?maximize[- ]outcomes",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Name the cost_per_outcome objective and rank on historical USD per outcome."
        )
    if ledger.get("allocations") and re.search(
        r"no established rollout.ready creative|no existing ad (?:qualifies|can be funded)|no existing ad is eligible",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "The allocation funds an existing ad. Reconcile it with the verified compatibility check."
        )
    draft = " ".join([rationale] + [x["finding"] for x in answer["analyzed"]])
    text = " ".join(
        [
            draft,
            str(answer["creative"]),
            str(answer.get("proposal") or ""),
            str(answer["analyzed"]),
        ]
    )
    if re.search(
        r"supplied (?:booking|allocation|plan)\b|immutable plan|propose_test|reviewer.s suggestion|"
        r"\b(?:ad|delivery|scope|outcome-report|secondary-report|video-segment|ab-test|ad-limit)-\d+\b|"
        r"(?:clearance|approval) (?:records?|entries|entry|evidence) (?:mark|find|show|confirm|reject)|"
        r"(?:recorded|supplied) clearance (?:is|rejects|marks)|supplied record marks .{0,35}approved|"
        r"(?:retain|keep) the booked",
        text,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Use source IDs and analyst compatibility. No internal plan or invented approval status."
        )
    regions = {
        c["metric"]["scope"]["scope_id"]: c.get("region", "")
        for c in ledger["candidates"]
    }
    for allocation in ledger["allocations"]:
        region = regions[allocation["scope"]["scope_id"]]
        if region and re.search(
            r"\b(?:do not|cannot|can't|decline to) (?:fund|book|allocate to|spend in) (?:the )?"
            + re.escape(region)
            + r"\s+(?:spend|market|placement|inventory)\b",
            rationale,
            re.IGNORECASE,
        ):
            raise ValueError(
                "Do not reject an entire funded market. Distinguish any excluded variant from funded inventory."
            )
    if not ledger["allocations"] and re.search(
        r"(?:^|[.!?,]\s+|\b(?:should|recommend|would)\s+)(?:book|fund|reserve|commit|allocate)\b(?!\s+(?:nothing|no\b|zero\b))",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "No booking passed the checks. Explain the binding constraint and any conditional remedy."
        )
    if re.search(
        r"(?:book|allocate|commit|reserve|leave|fund|hold|booking|allocate to)\b[^.!?\n]{0,30}(?:\$|USD\s*)\d|"
        r"(?:\$|USD\s*)\d+(?:\.\d+)? (?:unallocated|residual|allocated|to ad_|booking)|"
        r"(?:do not|cannot|can't|decline to) (?:book|approve|commit|allocate) (?:either|any|the rollout)|"
        r"(?:booking|rollout|allocation) (?:is |remains )?(?:unknown|undetermined)",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Omit booking amounts and instructions. The program renders the complete decision. Explain ranking and exclusions only."
        )
    if re.search(
        r"by exact division|(?:estimate|project|correspond|imply|yields?|forecast)\w*[^.!?]{0,28}\d+\.\d+ (?:retained |qualifying )?(?:outcomes|orders)",
        draft,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Use measured inputs and exact ratios. Do not invent or round-trip optional projections."
        )
    # Do not turn an undated aggregate into a certified final rate or count.
    for b in packet["rows"]:
        if not b["scope"]["eligible"] or b["reference"]:
            continue
        for table, field, wanted, expression in (
            (
                "secondary_reports",
                "metric",
                packet["request"]["secondary_metric"],
                r"\bsettled (?:[\w-]+ ){0,2}(?:[\w-]*rates?|secondary reports?)\b|\bis settled:\s*\d+/|rates? (?:are |is )?reported and settled",
            ),
            (
                "outcome_reports",
                "event",
                packet["request"]["success_event"],
                r"\b(?:eligible|its|the|using the) settled (?:\d+ |(?:historical )?(?:qualifying )?(?:count|result)\b)",
            ),
        ):
            records = [r for r in b[table] if r[field] == wanted]
            if not records:
                continue
            latest = records[-1]
            if (
                latest.get("settles_on")
                or "final" in (latest.get("measurement_definition") or "").lower()
            ):
                continue
            for m in re.finditer(expression, draft, re.IGNORECASE):
                before = draft[max(0, m.start() - 55) : m.start()]
                if re.search(
                    r"\b(?:until|if|when|after|once|unless|wait for|require|no|not)\b[^.!?]*$",
                    before,
                    re.IGNORECASE,
                ):
                    continue
                raise ValueError(
                    "Use reported rather than settled without a documented settlement."
                )
    # An explicit null date permits a usable count without proving a dated close.
    asserted = re.search(
        r"\b(?:its|the|both|final|reported|all|historical|supplied) (?:final )?settled "
        r"(?:[\w-]+ ){0,2}(?:reports?|results?|rates?|figures?|outcomes?|counts?)\b|"
        r"\breports? (?:are|is) settled\b",
        draft,
        re.IGNORECASE,
    )
    if asserted and not re.search(
        r"(?:if|when|until|unless|once|after) $",
        draft[: asserted.start()],
        re.IGNORECASE,
    ):
        secondary_claim = bool(re.search(r"\brates?\b", asserted[0], re.IGNORECASE))
        req = packet["request"]
        table, field, metric = (
            ("secondary_reports", "metric", req["secondary_metric"])
            if secondary_claim
            else ("outcome_reports", "event", req["success_event"])
        )
        controlling = [
            r
            for b in packet["rows"]
            if b["scope"]["eligible"] and not b["reference"]
            for r in b[table]
            if r[field] == metric
        ]
        if controlling and all(
            not r.get("settles_on") or r["settles_on"] > req["as_of"]
            for r in controlling
        ):
            raise ValueError(
                "Say reported for numeric aggregates without a documented settlement."
            )
    if any(
        c["metric"]["secondary"]["status"] == "pending" for c in ledger["candidates"]
    ) and re.search(
        r"pending (?:alone )?is not (?:a |an )?(?:stated )?(?:exclusion|disqualifier)",
        draft,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Pending quality cannot authorize spend without a passing explicit bound."
        )
    if any(
        c["metric"]["secondary"]["meets_limit"] is True for c in ledger["candidates"]
    ) and re.search(
        r"reported proxy|proxy.pass|(?:exact|requested) (?:audit )?rate cannot be calculated",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Use the reported matching secondary metric under the request definition. Do not substitute a proxy."
        )
    if re.search(
        r"(?:confirm|verify|recheck) (?:whether |that )?(?:the )?(?:reported|aggregate)[^.!?]{0,90}(?:qualif|satisf|match)",
        rationale,
        re.IGNORECASE,
    ) and re.search(
        r"individual (?:receipts|orders)|raw (?:orders|records|IDs)|code.level deduplication",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Matching published aggregates can be used without auditing individual records."
        )
    if (
        "separate test slot" in q.lower()
        and ledger["tests"]
        and ledger["tests"][0]["fits_budget"]
        and re.search(
            r"(?:not feasible|infeasible|cannot be funded)[^.!?]{0,55}(?:placement|scope) cap",
            rationale,
            re.IGNORECASE,
        )
    ):
        raise ValueError(
            "Assess the separate test from the balance. Do not transfer the rollout cap to a distinct slot."
        )
    if "engagement target" in q.lower() and not re.search(
        r"definition|defined|comparable|window|apples.to.apples|like.for.like|what counts|attribution",
        rationale,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Explain comparability of engagement definitions and measurement windows for the requested benchmark."
        )
    if "peer creative" in q.lower():
        peers = {
            b["ad"]["ad_id"] for b in packet["rows"] if b["ad"]["ad_source"] == "peer"
        }
        if peers and not any(
            item["source_id"] in peers
            or any(
                b["ad"]["ad_id"] in peers
                and b["delivery"]["delivery_id"] == item["source_id"]
                for b in packet["rows"]
            )
            for item in answer["creative"]
        ):
            raise ValueError(
                "Source the requested idea to the actual peer ad or its delivery."
            )
    if any(
        "ready for pickup" in c["proposed_change"].lower() for c in answer["creative"]
    ) and not any(
        "ready for pickup" in (b["ad"]["ad_copy"] or "").lower()
        for b in packet["rows"]
        if not b["reference"]
    ):
        raise ValueError("Do not promise unverified pickup readiness.")
    proposal = answer.get("proposal")
    if proposal:
        arms = " ".join(proposal["arms"])
        if ledger["tests"] and re.search(
            r"\$\s*\d|USD\s*\d", proposal["decision_rule"], re.IGNORECASE
        ):
            raise ValueError(
                "Omit prices from the switch rule. The calculator supplies the quote and affordability separately."
            )
        if re.search(r"location errors?", q, re.IGNORECASE) and not re.search(
            r"location|wrong (?:store|parlour)|misdirect",
            proposal["decision_rule"],
            re.IGNORECASE,
        ):
            raise ValueError(
                "Specify how to measure location errors or explain why the reports cannot measure them."
            )
        if re.search(r"workflow earlier|before the demo preview", q, re.IGNORECASE):
            anchor = "workflow" if "workflow earlier" in q.lower() else "preview"
            if any(anchor not in a.lower() for a in proposal["arms"]):
                raise ValueError(
                    "Name the same workflow or preview in each arm and vary only the requested cue or timing."
                )
        if "finance-specific examples" in q.lower() and not re.search(
            r"example|scenario|use case", arms, re.IGNORECASE
        ):
            raise ValueError(
                "Specify a finance-specific example in the treatment, without claiming it appears in the guide."
            )
        if "concrete cost-ownership example" in q.lower() and not re.search(
            r"example|e\.g\.|illustrative", arms, re.IGNORECASE
        ):
            raise ValueError(
                "Identify a concrete illustrative cost and its owner in the treatment."
            )
        if "first-flavor" in q.lower() and re.search(
            r"one featured (?:\w+ ){0,3}flavo[u]?r", arms, re.IGNORECASE
        ):
            raise ValueError(
                "Name the same specific flavor in both arms using supplied copy."
            )
        video_control = any(
            not b["reference"]
            and b["ad"]["ad_id"] in proposal["arms"][0].split()
            and b["ad"]["media_path"].lower().endswith(".mp4")
            for b in packet["rows"]
        )
        if re.search(r"\bstill[- ]image\b", arms, re.IGNORECASE) and (
            re.search(r"video", arms, re.IGNORECASE)
            or (
                video_control
                and re.search(
                    r"current|as.is|unchanged", proposal["arms"][0], re.IGNORECASE
                )
            )
        ):
            raise ValueError(
                "For a single visual effect keep format identical in the two arms."
            )

        limit = float(packet["request"]["secondary_limit_pct"])
        thresholds = re.findall(
            r"(\d+(?:\.\d+)?)\s*(?:%|percent)", proposal["decision_rule"], re.IGNORECASE
        )
        if limit not in map(float, thresholds) or not re.search(
            r"settle|mature|complete|final|closed|review window",
            proposal["decision_rule"],
            re.IGNORECASE,
        ):
            raise ValueError(
                "Require mature results and name the exact secondary percentage threshold in the switch rule."
            )


def validate_inspection(condition, check, packet=None):
    """Require direct evidence of the signed condition, separately from performance."""
    if check.get("uncertain") and (check["approved"] or not condition):
        raise ValueError(
            "Withhold unresolved mandatory placements. Do not invent a requirement."
        )
    if (
        condition
        and check["approved"]
        and re.search(
            r"cannot (?:establish|verify|confirm)|unclear whether|ambiguous whether|uncertain whether",
            check["evidence"],
            re.IGNORECASE,
        )
    ):
        raise ValueError("Mark an unverified mandatory term uncertain and withhold.")
    rule = condition.casefold()
    detail = check["evidence"].casefold()
    if (
        "destination" in rule
        and "unchanged" in rule
        and not check["approved"]
        and re.search(
            r"no destination|destination (?:is |was )?(?:not (?:supplied|provided)|unverified|unknown)",
            detail,
        )
    ):
        raise ValueError(
            "Reuse the existing destination unchanged. Assess the required visual condition independently."
        )
    copy = detail
    if packet is not None:
        copy = next(
            (b["ad"]["ad_copy"] or "").casefold()
            for b in packet["rows"]
            if b["delivery"]["delivery_id"] == check["delivery_id"]
        )
    if (
        "walkthrough copy" in rule
        and not check["approved"]
        and re.search(r"draft to published", copy)
    ):
        raise ValueError(
            "Walkthrough copy can be one explicit action with a starting and ending state. No separate visual demonstration is required."
        )
    if (
        not check["approved"]
        and "show" in rule
        and "hero" in rule
        and not re.search(r"copy|caption|text|mention|wording", rule)
        and re.search(
            r"(?:copy|caption|text) .{0,45}(?:mentions?|offers?|says?|includes?|promotes?|names?)",
            detail,
        )
    ):
        raise ValueError(
            "Assess only the pictured products for a visual hero restriction. A mention in copy is not a pictured hero."
        )
    if (
        "build" in rule
        and "planning" in detail
        and not check.get("uncertain")
        and not re.search(r"explicitly (?:says|mentions|states) .{0,8}build", detail)
    ):
        raise ValueError(
            "Planning alone does not verify a build message. Mark the semantic near match uncertain unless building is explicit."
        )
    if (
        "inventory is available if" in rule
        and not check["approved"]
        and re.search(
            r"does not establish .{0,30}inventory|inventory .{0,20}(?:not confirmed|unverified)",
            detail,
        )
    ):
        raise ValueError(
            "The handoff supplies availability when its visual condition is met. No additional inventory proof is required."
        )
    if (
        "only cleared render" in rule
        and not check["approved"]
        and re.search(
            r"caption adds|adds? .{0,85}before|extra (?:line|sentence)|additional (?:line|sentence)|prefixed|opening line|not unchanged",
            detail,
        )
    ):
        raise ValueError(
            "Compare each variant to its own supplied caption and CTA, not to another ad. Existing differences are allowed."
        )
    if ("only cleared render" in rule or "signed placement crop" in rule) and (
        not re.search(r"crop|top \d+%", detail)
        or re.search(
            r"crop was delivered|no evidence of the (?:required )?(?:top \d+% )?crop|"
            r"delivered frame shows the full|rather than evidence of the required",
            detail,
        )
    ):
        raise ValueError(
            "Judge the labeled future crop for any surviving address and the caption and CTA separately. Historical delivery of that crop is not required."
        )
    if (
        check["approved"]
        and "artwork must show" in rule
        and "breakdown" in rule
        and not re.search(
            r"\b(row|rows|chart|table|column|example|line item|dashboard|figure|graph)\b",
            detail,
        )
    ):
        raise ValueError(
            "Identify an actual grouping row, chart or example with its visible label. Naming available dimensions in a headline does not show a breakdown."
        )
    if (
        not check["approved"]
        and "test-mode only" in rule
        and "destination" in detail
        and re.search(
            r"does not establish|cannot verify|unverified|no evidence", detail
        )
    ):
        raise ValueError(
            "The signed handoff states the test-mode destination. Assess the visual conditions separately."
        )

    if (
        not check["approved"]
        and "visible in the cut" in rule
        and not re.search(
            r"throughout|every frame|continuously|entire (?:cut|video)", rule
        )
        and re.search(
            r"remain[s]? visible|ending|end card|throughout|every frame|continuously",
            detail,
        )
    ):
        raise ValueError(
            "Check the middle frames for simultaneous visibility. A cue required in the cut need not persist into the ending."
        )


def verify_observations(answer, frames):
    """Require a real source frame for reported visual times, excluding proposed edits."""
    for rec in answer["creative"]:
        sid = rec["source_id"]
        observed = " ".join(rec.get(k, "") for k in ("reference", "element"))
        pool = (
            [f for f in frames if sid in (f["delivery_id"], f["ad_id"])]
            if sid.startswith(("delivery_", "ad_"))
            else frames
        )
        tokens = re.findall(r"\b[0-9a-f]{12}\b", observed)
        if any(
            not any(f["frame_sha256"].startswith(k) for f in frames) for k in tokens
        ):
            raise ValueError("Cite only supplied frame hashes.")
        if tokens and not any(f["frame_sha256"][:12] in tokens for f in pool):
            raise ValueError(
                "The cited frame belongs to a different source. Use one source per observation."
            )
        # A reported interval is a pair of boundaries, not two sampled frame claims.
        ranges = r"(\d[\d,]*(?:\.\d+)?)\s*(?:ms\s*)?(?:[-–—]|to)\s*(\d[\d,]*(?:\.\d+)?)\s*ms\b"
        for bounds in re.finditer(ranges, observed, re.IGNORECASE):
            lo, hi = [float(v.replace(",", "")) for v in bounds.groups()]
            if not any(
                f["time_ms"] is not None
                and lo <= f["time_ms"] < hi
                and (
                    not f["intervals"]
                    or any(a <= lo < b for a, b in f["intervals"])
                    and any(a < hi <= b for a, b in f["intervals"])
                )
                for f in pool
            ):
                raise ValueError(
                    "Check the cited interval against the source's played footage."
                )
        observed = re.sub(ranges, " ", observed, flags=re.IGNORECASE)
        for stamp in re.finditer(
            r"(?<![\d,.])(\d[\d,]*(?:\.\d+)?)\s*ms\b", observed, re.IGNORECASE
        ):
            point = float(stamp[1].replace(",", ""))
            context = observed[: stamp.start()]
            named = re.findall(r"\bdelivery_\d+\b", context)
            local = (
                [f for f in frames if f["delivery_id"] == named[-1]] if named else pool
            )
            if not any(
                f["time_ms"] is not None and abs(point - f["time_ms"]) < 1
                for f in local
            ):
                raise ValueError(
                    "Cite an actual frame time for this source. No timestamps on stills. Put proposed timings only in the proposed edit."
                )


def verify_arithmetic(answer, packet, ledger):
    """Check explicit divisions and two-decimal historical-rate scenarios against raw operands."""
    prose = " ".join(
        [answer["rationale"]] + [x["finding"] for x in answer["analyzed"]]
    ).replace("**", "")
    if packet["request"].get("objective") == "net_value" and not ledger.get(
        "scenarios"
    ):
        amounts = set()
        yields = set()
        for candidate in ledger["candidates"]:
            metric = candidate["metric"]
            primary = metric["primary"]
            if primary["name"] == "net_value" and primary["value"] is not None:
                net = Fraction(str(primary["value"]))
                spend = Fraction(str(metric["spend_usd"]))
                amounts.update((net, net + spend))
                if spend:
                    yields.add(net / spend)
                    amounts.add(round(1 + net / spend, 2))
                amounts.update(
                    Fraction(str(primary[k]))
                    for k in ("net_unit_usd", "net_per_spend_usd")
                    if primary.get(k) is not None
                )
        amounts.update(round(abs(x - y), 2) for x in yields for y in yields if x != y)
        for rate in yields:
            gross = f"{float(round(rate + 1, 2)):.2f}"
            net = f"{float(round(rate, 2)):.2f}"
            if (
                re.search(
                    r"(?:USD\s*|\$)" + re.escape(gross) + r"\s+(?:per|gross)", prose
                )
                and net not in prose
            ):
                raise ValueError(
                    "Quote the net_per_spend_usd figure after media, not the gross ratio."
                )
        for token in re.finditer(
            r"(?:USD\s*|\$)(\d[\d,]*(?:\.\d+)?)\s+(?:gross(?: contribution| value)?|net(?: contribution| value)?|order value)\b",
            prose,
            re.IGNORECASE,
        ):
            v = Fraction(token[1].replace(",", ""))
            if amounts and v not in amounts:
                raise ValueError(
                    "Use the supplied historical net values exactly. Omit intermediate gross amounts."
                )
    for m in re.finditer(
        r"(?<![\w.,])\$?(\d[\d,]*(?:\.\d+)?)\s*(?:/|÷)\s*(\d+)\s*(?:=|is|≈)\s*(?:USD\s*|\$)(\d+(?:\.\d+)?)",
        prose,
    ):
        a, b, v = [Fraction(x.replace(",", "")) for x in m.groups()]
        if not b or round(a / b, len(m[3].partition(".")[2])) != v:
            raise ValueError(
                "Check the division using unrounded amounts and round half-even."
            )
    for ratio in re.finditer(
        r"(?<![\d.,])(\d[\d,]*)\s*/\s*(\d[\d,]*)\s*(?:=|≈|\()\s*(\d+(?:\.\d+)?)%", prose
    ):
        a, b, v = [Fraction(x.replace(",", "")) for x in ratio.groups()]
        if not b or abs(a * 100 / b - v) > Fraction(
            1, 2 * 10 ** len(ratio[3].partition(".")[2])
        ):
            raise ValueError(
                "Check the percentage against the cited numerator and denominator."
            )
    hits = re.findall(
        r"(?<![\d.$,])(\d+\.\d{2})\s+(?:(?:new|retained|eligible|qualified|qualifying|fulfilled|confirmed|verified|first|final|paid|additional|working|featured|expected|net|test.mode|app|unique|projected|successful|completed|historical|estimated|intended|kept|attributed|assigned|grocery|gift|demo|attended|kit|incremental)\s+){0,5}(?:orders|claims|requests|downloads|opens|purchases|outcomes|reviews|units|demos|checkouts|installs|attendees|completions|publications|appointments|workspaces)\b",
        prose,
        re.IGNORECASE,
    )
    if not hits:
        return
    bases = {Fraction(100), Fraction(packet["request"]["budget_usd"])}
    bases.update(Fraction(str(x["allocation_usd"])) for x in ledger["allocations"])
    rates = set()
    for cand in ledger["candidates"]:
        m = cand["metric"]
        if m["qualifying_outcomes"] is not None and m["spend_usd"]:
            rates.add(
                Fraction(m["qualifying_outcomes"]) / Fraction(str(m["spend_usd"]))
            )
    allowed = {round(x * y, 2) for x in rates for y in bases}
    if any(Fraction(v) not in allowed for v in hits):
        raise ValueError(
            "Omit unsupported projections. Use exact counts and historical spend before rounding yields per USD 100."
        )
