"""Common spending guard for the Studio text and image clients."""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import httpx

from app.brief.model import ModelError


class Budget:
    """Reserve integer microdollars before I/O, including other workers' reservations."""

    def __init__(self, path: Path, limit_usd: str, *, provider_limits=None):
        amount = Decimal(limit_usd)
        if not amount.is_finite() or not 0 <= amount <= 1_000_000:
            raise ValueError("Invalid MODEL_BUDGET_USD")
        self.limit = int(amount * 1_000_000)
        self.provider_limits = {}
        for provider, value in (provider_limits or {}).items():
            limit = Decimal(value)
            if not limit.is_finite() or not 0 <= limit <= 1_000_000:
                raise ValueError("Invalid provider budget")
            self.provider_limits[provider] = int(limit * 1_000_000)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS studio_spend (
                    id INTEGER PRIMARY KEY,
                    model TEXT NOT NULL,
                    micros INTEGER NOT NULL CHECK (micros >= 0),
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Older ledgers have spend rows but no usage evidence. Leave those rows untouched.
            db.execute("""
                CREATE TABLE IF NOT EXISTS studio_token_usage (
                    spend_id INTEGER PRIMARY KEY REFERENCES studio_spend(id),
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cached_tokens INTEGER,
                    cache_write_tokens INTEGER,
                    duration_ms INTEGER NOT NULL
                )
            """)

    @classmethod
    def from_env(cls, data_dir):
        return cls(
            Path(data_dir) / "studio-usage.sqlite3",
            os.getenv("MODEL_BUDGET_USD", "5"),
            provider_limits={
                p: os.environ[p + "_BUDGET_USD"]
                for p in ("GEMINI", "OPENAI")
                if p + "_BUDGET_USD" in os.environ
            },
        )

    def reserve(self, model: str, micros: int) -> int:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            (spent,) = db.execute("SELECT coalesce(sum(micros), 0) FROM studio_spend").fetchone()
            if spent + micros > self.limit:
                raise ModelError("quota", {"reason": "deployment_budget"})
            provider = "GEMINI" if model.lower().startswith("gemini-") else "OPENAI"
            if provider in self.provider_limits:
                (usage,) = db.execute(
                    "SELECT coalesce(sum(micros),0) FROM studio_spend WHERE (model LIKE 'gemini-%')=?",
                    (provider == "GEMINI",),
                ).fetchone()
                if usage + micros > self.provider_limits[provider]:
                    raise ModelError("quota", {"reason": "provider_budget"})
            return db.execute(
                "INSERT INTO studio_spend(model, micros, status) VALUES (?, ?, 'reserved')",
                (model, micros),
            ).lastrowid

    def settle(self, reservation: int, micros: int):
        self.settle_with_usage(reservation, micros, None, 0)

    def settle_with_usage(self, reservation: int, micros: int, usage, duration_ms: int):
        """One transaction per physical response. No prompt, user or provider identifiers."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "UPDATE studio_spend SET micros=?, status='estimated' WHERE id=?",
                (micros, reservation),
            )
            if usage is not None:
                db.execute(
                    """INSERT INTO studio_token_usage (
                        spend_id,input_tokens,output_tokens,cached_tokens,cache_write_tokens,duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        reservation,
                        usage["input_tokens"],
                        usage["output_tokens"],
                        usage.get("cached_tokens"),
                        usage.get("cache_write_tokens"),
                        duration_ms,
                    ),
                )


def token_cost(usage, rates: dict[str, str]) -> int | None:
    """Rates in USD per million tokens. Missing/invalid counts retain the reservation."""
    if not isinstance(usage, dict):
        return None
    cost = Decimal(0)
    for name, rate in rates.items():
        count = usage.get(name)
        if type(count) is not int or not 0 <= count <= 100_000_000:
            return None
        cost += count * Decimal(rate)
    return int(cost.to_integral_value(rounding=ROUND_CEILING))


class PaidClient:
    """No fallback, redirects or transport retries. Never store provider bodies in errors."""

    provider: str
    url: str
    max_response_bytes: int

    def __init__(self, *, budget: Budget, token: str, model: str, transport=None):
        self.budget = budget
        self._token = token.strip()
        self.configured = bool(self._token)
        self.model = model
        self.transport = transport
        self.lock = asyncio.Lock()

    def token_counts(self, usage: dict) -> dict:
        """Normalize provider counters after token_cost validates the required counts."""
        raise NotImplementedError

    async def request(self, headers, body, reserve_micros: int, rates):
        rid = await asyncio.to_thread(self.budget.reserve, self.model, reserve_micros)
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                transport=self.transport, trust_env=False, timeout=httpx.Timeout(None, connect=10)
            ) as client:
                async with client.stream("POST", self.url, headers=headers, json=body) as response:
                    status = response.status_code
                    if status != 200:
                        code = {401: "auth", 403: "auth", 429: "quota"}.get(
                            status, "temporary" if status >= 500 else "execution"
                        )
                        raise ModelError(code, {"http_status": status, "provider": self.provider})
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > self.max_response_bytes:
                            raise ModelError("output_limit")
                        raw.extend(chunk)
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError()
        except httpx.TimeoutException:
            raise ModelError("timeout") from None
        except httpx.HTTPError:
            raise ModelError("temporary") from None
        except (ValueError, RecursionError):
            raise ModelError("invalid_response") from None

        # Even a refusal or a malformed answer may have cost tokens.
        duration_ms = round(1000 * (time.monotonic() - started))
        amount = token_cost(result.get("usage"), rates)
        counts = None
        if amount is not None:
            counts = self.token_counts(result["usage"])
            # Experiment allowance wrappers may only support the original settle method.
            settle = getattr(self.budget, "settle_with_usage", None)
            if settle is None:
                await asyncio.to_thread(self.budget.settle, rid, amount)
            else:
                await asyncio.to_thread(settle, rid, amount, counts, duration_ms)
        return result, amount, counts
