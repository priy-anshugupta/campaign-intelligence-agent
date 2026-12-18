"""Batch validation, mutation evidence, and usage accounting."""

import json
import sys
from collections import defaultdict
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evaluation.audit import Audit, pair
from sources import DATA, HEADER, read_csv


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf8", newline="\n")
    tmp.replace(path)


def parse_record(row):
    if list(row) != HEADER:
        raise ValueError("Invalid header or row width")
    return {
        k: json.loads(v)
        if k.endswith("_json")
        else float(v)
        if k == "unallocated_budget_usd"
        else v
        for k, v in row.items()
    }


def check_sample(row, expected):
    problems = []

    def allocations(x):
        return {pair(a): a["allocation_usd"] for a in x["allocations_json"]}

    if (
        allocations(row) != allocations(expected)
        or row["unallocated_budget_usd"] != expected["unallocated_budget_usd"]
    ):
        problems.append("worked allocation")

    def metrics(x):
        return {pair(m): m for m in x["decision_metrics_json"]}

    actual, worked = metrics(row), metrics(expected)
    if actual.keys() != worked.keys():
        problems.append("worked metric coverage")
    for key in actual.keys() & worked.keys():
        for field in ("primary", "secondary"):
            a, b = actual[key][field], worked[key][field]
            if any(
                a.get(k) != b.get(k)
                for k in ("status", "name", "unit", "operator", "limit", "meets_limit")
            ):
                problems.append("worked metric state")
            if a["value"] != b["value"] and (
                None in (a["value"], b["value"])
                or abs(a["value"] - b["value"]) > 0.010001
            ):
                problems.append("worked metric value")
    for item in expected["comparisons_json"]:
        if not any(
            (x["status"], x["comparison_id"]) == (item["status"], item["comparison_id"])
            for x in row["comparisons_json"]
        ):
            problems.append("missing worked test")
    if (
        expected["creative_recommendations_json"]
        and not row["creative_recommendations_json"]
    ):
        problems.append("missing worked creative")
    return sorted(set(problems))


# Standard short-context rates, USD per million. See PRD §9. Update before switching service tier.
# Input, output, cached input, 30-minute write. https://developers.openai.com/api/docs/pricing
RATES = {
    "gpt-6-luna": (0.10, 0.50, 0.01, 0.125),
    "gpt-6.2-sol": (2, 10, 0.1, 2.5),
    "gpt-6.1-terra": (1, 5, 0.05, 1.25),
    "gpt-6.3-astra": (8, 40, 0.4, 10),
}


def billed_nusd(name, usage, tier):
    """Round fractions of a nanodollar up per call. Include cache writes."""
    d = usage.get("input_tokens_details") or {}
    r, w = d.get("cached_tokens") or 0, d.get("cache_write_tokens") or 0
    long_write = (d.get("cache_write_tokens_details") or {}).get("ttl_12h_tokens") or 0
    i, o = usage["input_tokens"], usage["output_tokens"]
    if min(i - r - w, r, w - long_write, long_write, o) < 0 or tier not in (
        "flex",
        "default",
    ):
        raise ValueError("Unrecognized usage")
    normal, out, cache, write = (round(p * 1000) for p in RATES[name])
    cost = (i - r - w) * normal + r * cache + (w + long_write) * write
    if i > 272000 and tier == "flex":
        cost = 2 * cost + (3 * o * out + 1) // 2
    else:
        cost += o * out
    return (cost + 1) // 2 if tier == "flex" else cost


def usage_report(traces, offline):
    lines = [
        "# " + ("MOCK ONLY — offline" if offline else "OpenAI") + " usage report",
        "",
    ]
    totals = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0])
    timings = []
    for t in traces:
        timings.append(
            sum(c["seconds"] for c in t.get("aborted_calls", []) + t["calls"])
        )
        for call in t.get("aborted_calls", []) + t["calls"]:
            name = call["model"]
            tier = call.get("service_tier", call.get("requested_tier", "default"))
            entry = totals[name + " / " + tier if not offline else name]
            entry[0] += 1
            usage = call.get("usage")
            if not usage:
                if not offline:
                    entry[-1] += 1
                continue
            details = usage.get("input_tokens_details") or {}
            cached = details.get("cached_tokens", 0) or 0
            writes = details.get("cache_write_tokens", 0) or 0
            i, o = usage["input_tokens"], usage["output_tokens"]
            cost = billed_nusd(name, usage, tier) / 1e9
            for idx, v in enumerate([i, o, cached, writes, cost], 1):
                entry[idx] += v
    n = len(traces)
    if not offline:
        calls = [c for t in traces for c in t.get("aborted_calls", []) + t["calls"]]
        retries = sum(c.get("attempt", 1) > 1 for c in calls)
        reviews = sum(c.get("stage") == "Verdict" for c in calls)
        revisions = sum("revision" in t for t in traces)
        lines += [
            f"{retries} retries, {reviews} review attempts, {revisions} revised cases.",
            "",
        ]
    if offline:
        lines.append("Simulated calls only. No network usage, token counts or charges.")
    else:
        lines.append(
            "OpenAI API. Tier per row. Flex costs 50% of Standard. [Pricing](https://developers.openai.com/api/docs/pricing). "
            "Includes review calls. Cached reads and disclosed cache writes are subsets of input. "
            "Other inputs use standard rates. Compare with billing for cache, regional and tier differences."
        )
    lines += [
        "",
        "| Model | Calls | Input | Output | Total tokens | Cached | Writes | USD | Calls lacking usage |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    overall = [sum(x) for x in zip(*totals.values())]
    for name, values in [*totals.items(), ("All", overall)]:
        calls, i, o, cache, writes, usd, missing = values
        lines.append(
            f"| {name} | {calls} | {i} | {o} | {i + o} | {cache} | {writes} | {usd:.6f} | {missing} |"
        )
    timings.sort()
    lines.extend(
        [
            "",
            f"{n} cases. Mean {(i + o) / n:.2f} tokens and USD {usd / n:.6f} per case. Estimated total USD {usd:.6f}.",
            f"Summed request seconds per case, p50 {timings[n // 2]:.2f}, p95 {timings[int(n * 0.95)]:.2f}.",
        ]
    )
    if missing:
        lines.append(
            "Usage incomplete. Unmetered attempts are excluded from the estimated charge."
        )
    return "\n".join(lines) + "\n"


def evaluate(folder, requests, archive, offline, samples):
    raw = (folder / "plans.csv").read_bytes()
    if b"\r" in raw or raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("Expected UTF-8 LF CSV")
    rows = [parse_record(x) for x in read_csv(folder / "plans.csv")]
    ids = [a["case_id"] for a in requests]
    if [x["case_id"] for x in rows] != ids or len(set(ids)) != len(ids):
        raise ValueError("Case ID coverage or order mismatch")
    if {f.stem for f in (folder / "traces").glob("*.json")} != set(ids):
        raise ValueError("Trace coverage mismatch")
    worked = (
        {y["case_id"]: parse_record(y) for y in read_csv(DATA / "sample_output.csv")}
        if samples
        else {}
    )
    audit = Audit(archive)
    traces, failures, reviews = [], {}, {}
    lines = [
        "# " + ("MOCK ONLY — " if offline else "") + "Case evaluations",
        "",
        "Checks cover retrieved history, evidence IDs, independent metric reconstruction, scopes, caps, "
        "rank, comparison membership, pricing and CSV integrity. "
        + (
            "PASS means offline mechanical checks only. Generated language, creative approval and causal "
            "interpretation are simulated."
            if offline
            else "Semantic assessment uses an additional model call. Review disputed decisions before release."
        ),
        "",
    ]
    for req, row in zip(requests, rows):
        key = req["case_id"]
        t = json.loads((folder / "traces" / f"{key}.json").read_text(encoding="utf8"))
        traces.append(t)
        issues = audit.inspect(req, row, t)
        if t["mode"] != ("mock" if offline else "live"):
            issues.append("invalid mode")
        if samples:
            issues.extend(check_sample(row, worked[key]))
        if issues:
            failures[key] = issues
        review = t.get("review", {})
        if not offline and (
            review.get("decision") != "supported" or review.get("problems")
        ):
            reviews[key] = review.get("problems") or ["Semantic review incomplete"]
        verdict = "FAIL" if issues else "REVIEW" if key in reviews else "PASS"
        lines.append(f"## [{key}](traces/{key}.json) — {verdict}")
        lines.append(
            f"Cutoff {req['as_of']}. {len(t['packet']['rows'])} deliveries. "
            f"{len(row['comparisons_json'])} comparisons. USD {row['unallocated_budget_usd']} held."
        )
        for c in t["ledger"]["candidates"]:
            m = c["metric"]
            if "outside authorized inventory" in c["rejected"]:
                continue
            amount = sum(
                x["allocation_usd"]
                for x in row["allocations_json"]
                if pair(x) == pair(m)
            )
            detail = ", ".join(c["rejected"]) or (
                "funded" if amount else "other option or cap"
            )
            if t["ledger"]["scenarios"]:
                detail = "signed projection and aggregate constraints"
            lines.append(
                f"- {pair(m)[0]} {pair(m)[1]} from {', '.join(c['reports'])}. "
                f"{m['primary']['name']} {m['primary']['value']} ({m['primary']['status']}), "
                f"quality {m['secondary']['value']}% ({m['secondary']['status']}), USD {amount}. {detail}."
            )
        lines.append(
            " ".join(issues + reviews.get(key, []))
            or "Reconstruction and booking checks passed."
        )
        lines.append("")
    summary = {
        "mode": "mock" if offline else "live",
        "cases": len(ids),
        "traces": len(traces),
        "eligible_metrics": sum(len(x["decision_metrics_json"]) for x in rows),
        "allocations": sum(len(x["allocations_json"]) for x in rows),
        "comparisons": sum(len(x["comparisons_json"]) for x in rows),
        "model_requests": sum(len(t["calls"]) for t in traces),
        "frames": sum(len(t["frames"]) for t in traces),
        "failures": failures,
        "reviews": reviews,
    }
    atomic(folder / "evaluation.md", "\n".join(lines) + "\n")
    atomic(folder / "usage_report.md", usage_report(traces, offline))
    atomic(folder / "summary.json", json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    from main import run_batch

    run_batch(replay=True)
