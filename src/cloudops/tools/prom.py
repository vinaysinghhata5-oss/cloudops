"""Prometheus: firing alerts and bounded instant queries (HTTP GET only)."""

from __future__ import annotations

import json
from typing import Any

import httpx
from claude_agent_sdk import tool

from ..config import settings
from ..guardrails import untrusted
from ._result import err, ok


@tool(
    "prometheus_alerts",
    "All Prometheus alerts that are firing or pending, with severity, labels, summary and since when. "
    "Use this for 'any incidents?' / 'what is alerting?'.",
    {"type": "object", "properties": {}, "additionalProperties": False},
)
async def prometheus_alerts(args: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as h:
            r = await h.get(f"{settings.prometheus_url}/api/v1/alerts")
    except httpx.HTTPError as e:
        return err(f"Prometheus unreachable: {type(e).__name__}")
    if r.status_code != 200:
        return err(f"Prometheus returned {r.status_code}")
    alerts = [
        {
            "alert": a["labels"].get("alertname"),
            "state": a["state"],
            "severity": a["labels"].get("severity"),
            "namespace": a["labels"].get("namespace"),
            "since": a.get("activeAt"),
            "summary": a.get("annotations", {}).get("summary"),
            "labels": {k: v for k, v in a["labels"].items() if k not in ("alertname", "severity", "namespace")},
        }
        for a in r.json()["data"]["alerts"]
    ]
    return ok(untrusted("prometheus:alerts", json.dumps(alerts, indent=1)))


@tool(
    "prometheus_query",
    "Run one PromQL instant query (read-only) and return up to 50 series. "
    "Examples: sum by (namespace) (rate(container_cpu_usage_seconds_total[5m])), "
    "ecommerce:http_errors:ratio5m, kube_pod_container_status_restarts_total > 0.",
    {
        "type": "object",
        "properties": {"promql": {"type": "string", "maxLength": 500}},
        "required": ["promql"],
        "additionalProperties": False,
    },
)
async def prometheus_query(args: dict[str, Any]) -> dict[str, Any]:
    q = args["promql"]
    if len(q) > 500:
        return err("Query too long (max 500 chars)")
    try:
        async with httpx.AsyncClient(timeout=20.0) as h:
            r = await h.get(f"{settings.prometheus_url}/api/v1/query", params={"query": q})
    except httpx.HTTPError as e:
        return err(f"Prometheus unreachable: {type(e).__name__}")
    body = r.json()
    if body.get("status") != "success":
        return err(f"Query failed: {body.get('error', r.status_code)}")
    res = body["data"]["result"]
    rows = [{"metric": s.get("metric"), "value": (s.get("value") or [None, None])[1]} for s in res[:50]]
    note = f"\n({len(res)} series, showing {len(rows)})" if len(res) > 50 else ""
    return ok(untrusted("prometheus:query", json.dumps(rows, indent=1) + note))


TOOLS = [prometheus_alerts, prometheus_query]
