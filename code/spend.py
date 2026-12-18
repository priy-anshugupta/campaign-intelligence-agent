"""Persistent Luna spend guard. No request content or credentials in the ledger."""

import json
import sqlite3
import threading
from decimal import Decimal
from typing import ClassVar

from evaluation.main import billed_nusd


class SpendLimit(RuntimeError):
    pass


class LunaGuard:
    # Full 1.05M context at the long-context Flex 12h write price plus 8192 outputs.
    reserve_nusd = 270_000_000
    lock = threading.Condition()
    active: ClassVar[set] = set()

    def __init__(self, path, model, usd):
        if model != "gpt-6-luna":
            raise ValueError("The Luna guard requires gpt-6-luna.")
        self.limit = (
            None if usd is None else min(3_000_000_000, int(Decimal(usd) * 10**9))
        )
        self.options = {"max_output_tokens": 8192, "service_tier": "flex"}
        if self.limit is not None and self.limit <= 0:
            raise ValueError("Expected a positive spend limit.")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS attempts (stage TEXT, nusd INTEGER, metered INTEGER)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS details (ticket INTEGER PRIMARY KEY, case_id TEXT,"
            "model TEXT, attempt INTEGER, requested TEXT, served TEXT, usage TEXT, status TEXT)"
        )

    def reserve(self, stage, key="", attempt=1, text_bytes=None, images=0):
        bound = self.reserve_nusd
        if text_bytes is not None:
            # One token per UTF-8 byte plus 32k for framing and 16k per <=640px
            # image, charged entirely at the highest long-context Flex cache rate.
            tokens = text_bytes + 32768 + 16384 * images
            bound = min(bound, tokens * 250 + self.options["max_output_tokens"] * 375)

        with self.lock:
            while True:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    spent = self.db.execute(
                        "SELECT COALESCE(SUM(nusd),0) FROM attempts"
                    ).fetchone()[0]
                    if self.limit is None or spent + bound < self.limit:
                        ticket = self.db.execute(
                            "INSERT INTO attempts VALUES (?, ?, 0)",
                            (stage, bound),
                        ).lastrowid
                        self.db.execute(
                            "INSERT INTO details VALUES (?,?,'gpt-6-luna',?,'flex',NULL,NULL,'reserved')",
                            (ticket, key, attempt),
                        )
                        break
                if not self.active or not self.lock.wait(timeout=920):
                    raise SpendLimit("Insufficient budget for another Flex request.")
            self.active.add((id(self), ticket))
            return ticket

    def finish(self, ticket, usage=None, tier=None, status="unknown"):
        # Dropped requests with unknown billing retain their full reservation.
        try:
            with self.db:
                if usage and tier in ("flex", "default"):
                    cost = billed_nusd("gpt-6-luna", usage, tier)
                elif status in ("400", "401", "403", "404", "429", "422"):
                    cost = 0
                else:
                    cost = None
                if cost is not None:
                    self.db.execute(
                        "UPDATE attempts SET nusd=?, metered=1 WHERE rowid=? AND metered=0",
                        (cost, ticket),
                    )
                self.db.execute(
                    "UPDATE details SET served=?, usage=?, status=? WHERE ticket=?",
                    (tier, json.dumps(usage), status, ticket),
                )
        finally:
            with self.lock:
                self.active.discard((id(self), ticket))
                self.lock.notify_all()
