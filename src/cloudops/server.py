"""In-cluster HTTP endpoints (ClusterIP only; NetworkPolicy admits the monitoring namespace).

GET  /healthz       liveness/readiness
GET  /metrics       Prometheus metrics
POST /alertmanager  Alertmanager webhook (bearer token) -> background investigation
"""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import metrics
from .alerts import Investigator, authorized, relevant_alerts
from .config import settings

log = logging.getLogger("cloudops.http")
MAX_BODY = 512 * 1024


def build_web_app(investigator: Investigator | None) -> web.Application:
    tasks: set[asyncio.Task] = set()

    async def healthz(_: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def prom(_: web.Request) -> web.Response:
        return web.Response(body=generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})

    async def alertmanager(request: web.Request) -> web.Response:
        if not authorized(request.headers.get("Authorization"), settings.alert_webhook_token):
            metrics.ALERTS.labels(result="unauthorized").inc()
            return web.json_response({"error": "unauthorized"}, status=401)
        if investigator is None:
            return web.json_response({"error": "alerting disabled"}, status=503)
        try:
            payload = json.loads(await request.content.read(MAX_BODY))
        except (ValueError, UnicodeDecodeError):
            return web.json_response({"error": "bad json"}, status=400)
        alerts = relevant_alerts(payload)
        result = investigator.admit(alerts)
        metrics.ALERTS.labels(result=result).inc()
        log.info(
            json.dumps(
                {
                    "event": "alert_webhook",
                    "result": result,
                    "alerts": len(alerts),
                    "names": sorted({a["labels"].get("alertname") for a in alerts}),
                }
            )
        )
        if result == "investigated":
            task = asyncio.create_task(investigator.investigate(alerts))
            tasks.add(task)  # keep a reference until done
            task.add_done_callback(tasks.discard)
        # Always 200 for valid calls: Alertmanager must not retry what we chose to skip.
        return web.json_response({"result": result})

    app = web.Application(client_max_size=MAX_BODY)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/metrics", prom)
    app.router.add_post("/alertmanager", alertmanager)
    return app


async def start(investigator: Investigator | None) -> web.AppRunner:
    runner = web.AppRunner(build_web_app(investigator), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", settings.http_port).start()  # noqa: S104 - in-cluster, NetworkPolicy-guarded
    log.info("http listening on :%d", settings.http_port)
    return runner
