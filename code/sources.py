"""Immutable local inputs. Do not join one-to-many snapshots before resolving them."""

import csv
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

CODE = Path(__file__).resolve().parent
ROOT = CODE.parent
DATA = ROOT / "dataset"
HEADER = (DATA / "output.csv").read_text(encoding="utf-8-sig").strip().split(",")


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(obj):
    return hashlib.sha256(compact(obj).encode()).hexdigest()


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def index(rows, field):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[field]].append(row)
    return grouped


class Archive:
    def __init__(self):
        self.tables = {}
        for path in DATA.glob("*.sqlite"):
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            self.tables[path.stem] = [
                dict(row) for row in db.execute(f'SELECT * FROM "{path.stem}"')
            ]
            db.close()
        self.briefs = {}
        for file in (DATA / "campaign_briefs").glob("*.md"):
            text = file.read_text(encoding="utf8")
            self.briefs[re.search(r"campaign_\d+", text)[0]] = text
        self.ads = {x["ad_id"]: x for x in self.tables["ads"]}
        self.scopes = {x["scope_id"]: x for x in self.tables["case_scopes"]}
        self.by_case = index(self.scopes.values(), "case_id")
        self.deliveries = {x["delivery_id"]: x for x in self.tables["delivery_report"]}
        self.by_scope = index(self.deliveries.values(), "scope_id")
        self.limits = index(self.tables["ad_limits"], "scope_id")
        self.histories = {
            k: index(self.tables[k], "delivery_id")
            for k in (
                "outcome_reports",
                "secondary_reports",
                "ab_tests",
                "video_segment_metrics",
            )
        }

    def retrieve(self, req):
        cutoff = req["as_of"]
        case = req["case_id"]
        ids = {
            x["delivery_id"]
            for s in self.by_case[case]
            for x in self.by_scope[s["scope_id"]]
        }
        refs = set(re.findall(r"delivery_\d+", req["question"]))
        # A named reference extract may be a client funnel report, not the peer asset.
        # Keep it and independently locate the requested brand for creative inspiration.
        question = req["question"].casefold()
        supplied_peer = any(
            self.ads[self.deliveries[k]["ad_id"]]["ad_source"] == "peer"
            for k in refs
            if k in self.deliveries
        )
        if not refs or not supplied_peer and "peer creative" in question:
            for row in self.deliveries.values():
                ad = self.ads[row["ad_id"]]
                if ad["ad_source"] != "peer" or ad["campaign_id"] != req["campaign_id"]:
                    continue
                if ad["brand"].casefold() in question or (
                    not supplied_peer
                    and re.search(r"\b(peer|competitor)\b", question)
                    and not re.search(r"delivery_\d+", question)
                ):
                    refs.add(row["delivery_id"])
        rows = []
        for key in sorted(ids | refs):
            d = self.deliveries[key]
            if d["delivery_date"] > cutoff:
                continue
            s = self.scopes[d["scope_id"]]
            ad = self.ads[d["ad_id"]]
            limits = sorted(
                (
                    x
                    for x in self.limits[s["scope_id"]]
                    if x["ad_id"] == d["ad_id"]
                    and x["reported_on"] <= cutoff
                    and x["effective_on"] <= cutoff
                ),
                key=lambda x: (x["effective_on"], x["reported_on"]),
            )
            if len(limits) > 1 and all(
                limits[-1][k] == limits[-2][k] for k in ("effective_on", "reported_on")
            ):
                raise ValueError("ambiguous authorization")
            bundle = {
                "scope": s,
                "delivery": d,
                "ad": ad,
                "reference": key not in ids,
                "limit": limits[-1] if limits else None,
                "superseded_limits": [x["limit_id"] for x in limits[:-1]],
            }
            for table, histories in self.histories.items():
                bundle[table] = sorted(
                    (x for x in histories[key] if x["reported_on"] <= cutoff),
                    key=lambda x: (x["reported_on"], x.get("segment_start_ms", 0)),
                )
            rows.append(bundle)
        return {"request": req, "brief": self.briefs[req["campaign_id"]], "rows": rows}


def evidence(packet):
    req = packet["request"]
    brief = packet["brief"].split("**Qualifying outcome**")[-1].splitlines()[0].strip()
    result = {
        req[
            "case_id"
        ]: f"{req['as_of']} | {req['objective']} | USD {req['budget_usd']} | "
        f"{req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}% | {req['question']}"
    }
    result[req["campaign_id"]] = brief
    for row in packet["rows"]:
        d, a, s = row["delivery"], row["ad"], row["scope"]
        key = d["delivery_id"]
        result[s["scope_id"]] = (
            f"{s['region']} {s['channel']} {s['language']} | eligible={s['eligible']} "
            f"| scope ceiling USD {s['max_spend_usd']}"
        )
        result[key] = (
            f"{d['ad_id']} in {s['scope_id']}, {d['delivery_date']}, USD {d['spend_usd']}"
        )
        if "engagement target" in req["question"].lower() and key in re.findall(
            r"delivery_\d+", req["question"]
        ):
            result[key] += (
                f" | {d['interactions']} interactions, {d['clicks']} clicks, {d['impressions']} impressions"
            )
        result[a["ad_id"]] = f"{a['brand']} | {a['ad_copy']} | CTA {a['cta']}"
        if row["limit"]:
            l = row["limit"]
            result[l["limit_id"]] = (
                f"{s['scope_id']} {a['ad_id']} USD {l['max_spend_usd']} from {l['effective_on']}. {l['reason']}"
            )
        for x in row["outcome_reports"]:
            result[x["report_id"]] = (
                f"{key} {x['event']} = {x['count']} on {x['reported_on']}. {x['measurement_definition'] or ''}"
            )
        for x in row["secondary_reports"]:
            result[x["report_id"]] = (
                f"{key} {x['metric']} {x['numerator']}/{x['denominator']} over {x['window_days']} days on {x['reported_on']}"
            )
        for x in row["ab_tests"]:
            cid = x["comparison_id"]
            result[cid] = (
                result.get(cid, "") + f"{x['arm_id']} {key} on {x['reported_on']}. "
            )
        for x in row["video_segment_metrics"]:
            result[x["segment_report_id"]] = (
                f"{key} [{x['segment_start_ms']},{x['segment_end_ms']}) ms. "
                f"{x['cta_clicks']} CTA clicks / {x['playbacks_at_start']} starts"
            )
    return result
