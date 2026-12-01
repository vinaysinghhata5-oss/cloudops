"""Alert auto-investigation: Alertmanager webhook -> read-only investigation -> Slack.

Guardrails specific to this path (it runs without a human asking):
  * the webhook needs a shared bearer token (fail closed if unset) on top of a
    NetworkPolicy that only lets the monitoring namespace connect
  * only firing critical/warning alerts; never Watchdog/InfoInhibitor/info
  * the same alert set is investigated at most once per dedupe window
  * at most N investigations per hour and one at a time (protects the Claude
    plan's limits and keeps an alert storm from becoming a model storm)
  * alert labels/annotations are passed to the model as untrusted data
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from . import agent, metrics
from .config import settings
from .guardrails import cap, redact, untrusted

log = logging.getLogger("cloudops.alerts")

SKIP_ALERTS = {"Watchdog", "InfoInhibitor"}
SEVERITIES = {"critical", "warning"}

Poster = Callable[[str, str | None], Awaitable[str | None]]  # (text, update_ts) -> ts


def authorized(header: str | None, token: str) -> bool:
    if not token:  # fail closed: no token configured = nobody may call
        return False
    expected = f"Bearer {token}"
    return hmac.compare_digest((header or "").encode(), expected.encode())


def relevant_alerts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        a
        for a in payload.get("alerts", [])
        if a.get("status") == "firing"
        and a.get("labels", {}).get("alertname") not in SKIP_ALERTS
        and a.get("labels", {}).get("severity") in SEVERITIES
    ]


def fingerprint(alerts: list[dict[str, Any]]) -> str:
    keys = sorted(a.get("fingerprint") or json.dumps(a.get("labels", {}), sort_keys=True) for a in alerts)
    return hashlib.sha256("|".join(keys).encode()).hexdigest()[:16]


class Investigator:
    def __init__(self, poster: Poster, clock: Callable[[], float] = time.monotonic):
        self.poster = poster
        self.clock = clock
        self._seen: dict[str, float] = {}
        self._starts: deque[float] = deque()
        self._lock = asyncio.Lock()  # one investigation at a time

    def admit(self, alerts: list[dict[str, Any]]) -> str:
        """Decide synchronously (so the webhook can answer fast): investigated|deduplicated|rate_limited|ignored."""
        if not alerts:
            return "ignored"
        now = self.clock()
        self._seen = {k: t for k, t in self._seen.items() if now - t < settings.alert_dedupe_seconds}
        key = fingerprint(alerts)
        if key in self._seen:
            return "deduplicated"
        while self._starts and now - self._starts[0] > 3600:
            self._starts.popleft()
        if len(self._starts) >= settings.alert_max_per_hour:
            return "rate_limited"
        self._seen[key] = now
        self._starts.append(now)
        return "investigated"

    async def investigate(self, alerts: list[dict[str, Any]]) -> None:
        names = sorted({a["labels"].get("alertname", "?") for a in alerts})
        sev = "critical" if any(a["labels"].get("severity") == "critical" for a in alerts) else "warning"
        icon = ":rotating_light:" if sev == "critical" else ":warning:"
        header = f"{icon} *{', '.join(names)}* ({sev}) fired"
        async with self._lock:
            metrics.IN_FLIGHT.inc()
            try:
                ts = await self.poster(f"{header} - cloudops is investigating…", None)
                answer = await agent.ask(build_prompt(alerts), requester="alertmanager", source="alert")
                await self.poster(f"{header}\n{cap(redact(answer), 3700)}\n_Automated read-only investigation._", ts)
            except Exception:
                log.exception("alert investigation failed")
            finally:
                metrics.IN_FLIGHT.dec()


def build_prompt(alerts: list[dict[str, Any]]) -> str:
    slim = [
        {
            "labels": a.get("labels", {}),
            "annotations": a.get("annotations", {}),
            "startsAt": a.get("startsAt"),
        }
        for a in alerts[:10]
    ]
    return (
        "A Prometheus alert just fired and nobody has looked at it yet. Investigate it with your read-only tools "
        "and find the most likely root cause. Start from what the alert names (namespace, pod, workload), check "
        "events/logs/metrics, and stop once the evidence is clear.\n"
        "Reply format: first line = likely cause in one sentence (say if you are unsure); then *Evidence* "
        "(bullets with the concrete facts you saw); then *Suggested fix* (commands or PR changes for a human). "
        "Under ~180 words.\n\n" + untrusted("alertmanager", json.dumps(slim, indent=1), limit=6000)
    )
