"""Prometheus metrics for the agent itself: run AI like any other production service."""

from __future__ import annotations

import os

from prometheus_client import Counter, Gauge, Histogram, Info

BUILD = Info("cloudops_build", "Build information")
BUILD.info({"version": os.environ.get("APP_VERSION", "dev")})

QUESTIONS = Counter(
    "cloudops_questions_total",
    "Requests handled, by source (slack|alert|cli) and outcome (answered|refused|rate_limited|error|timeout)",
    ["source", "outcome"],
)
TOOL_CALLS = Counter(
    "cloudops_tool_calls_total",
    "Tool calls the agent attempted; allowed=false means the guardrail denied it (possible prompt injection)",
    ["tool", "allowed"],
)
ANSWER_SECONDS = Histogram(
    "cloudops_answer_seconds",
    "Time from question to answer",
    ["source"],
    buckets=(2, 5, 10, 20, 30, 60, 90, 120, 180, 240, 300),
)
TURNS = Histogram("cloudops_agent_turns", "Agent turns per answer", buckets=(1, 2, 3, 5, 8, 12, 15, 20))
COST_USD = Counter(
    "cloudops_cost_usd_estimate_total",
    "Client-side API-price estimate of model usage (on a subscription this is usage, not billing)",
    ["source"],
)
ALERTS = Counter(
    "cloudops_alert_notifications_total",
    "Alertmanager notifications received, by result (investigated|deduplicated|rate_limited|ignored|unauthorized)",
    ["result"],
)
IN_FLIGHT = Gauge("cloudops_investigations_in_flight", "Investigations currently running")
