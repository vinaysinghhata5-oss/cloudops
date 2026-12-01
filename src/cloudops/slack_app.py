"""Slack front end: answers @cloudops mentions in a thread (Socket Mode, no public endpoint),
and posts alert investigations to the alert channel."""

from __future__ import annotations

import asyncio
import json
import logging
import re

from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.web.async_client import AsyncWebClient

from . import agent, metrics, server
from .alerts import Investigator
from .config import settings
from .guardrails import RateLimiter, cap, check_request, redact

log = logging.getLogger("cloudops.slack")
_MENTION = re.compile(r"<@[A-Z0-9]+>")
limiter = RateLimiter(settings.rate_limit_per_hour)


def build_app() -> AsyncApp:
    app = AsyncApp(token=settings.slack_bot_token)

    @app.event("app_mention")
    async def on_mention(event, say, client):
        user, channel = event.get("user", ""), event.get("channel", "")
        thread = event.get("thread_ts") or event["ts"]
        question = _MENTION.sub("", event.get("text", "")).strip()
        log.info(json.dumps({"event": "mention", "user": user, "channel": channel, "chars": len(question)}))

        refusal = check_request(
            user, channel, question, settings.allowed_users, settings.allowed_channels, settings.max_question_chars
        )
        outcome = "refused"
        if refusal is None and not limiter.allow(user):
            refusal = f"Rate limit: max {settings.rate_limit_per_hour} questions per hour."
            outcome = "rate_limited"
        if refusal:
            metrics.QUESTIONS.labels(source="slack", outcome=outcome).inc()
            await say(text=refusal, thread_ts=thread)
            return

        placeholder = await say(text=":mag: Looking into it…", thread_ts=thread)
        answer = await agent.ask(question, requester=user, source="slack")
        # Slack's limit is 40k chars per message; stay well under it.
        await client.chat_update(channel=channel, ts=placeholder["ts"], text=cap(redact(answer), 3900))

    @app.event("message")
    async def ignore_other_messages():  # the bot only acts on explicit mentions
        return

    return app


async def resolve_channel(client: AsyncWebClient, name_or_id: str) -> str | None:
    """Accept a channel ID (C...) or a name (#infra / infra). Needs channels:read for names."""
    value = name_or_id.lstrip("#")
    if re.fullmatch(r"[CG][A-Z0-9]{8,}", value):
        return value
    cursor = None
    while True:
        resp = await client.conversations_list(types="public_channel", limit=200, cursor=cursor, exclude_archived=True)
        for ch in resp["channels"]:
            if ch["name"] == value:
                return ch["id"]
        cursor = resp.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            return None


def make_poster(client: AsyncWebClient, channel_id: str):
    async def post(text: str, update_ts: str | None) -> str | None:
        if update_ts:
            await client.chat_update(channel=channel_id, ts=update_ts, text=text)
            return update_ts
        resp = await client.chat_postMessage(channel=channel_id, text=text)
        return resp["ts"]

    return post


async def run() -> None:
    if not (settings.slack_bot_token and settings.slack_app_token):
        raise SystemExit("SLACK_BOT_TOKEN and SLACK_APP_TOKEN must be set")
    if not settings.allowed_users:
        log.warning("ALLOWED_SLACK_USERS is empty: every request will be refused")

    app = build_app()
    investigator = None
    if settings.alert_webhook_token and settings.alert_channel:
        channel_id = await resolve_channel(app.client, settings.alert_channel)
        if channel_id:
            investigator = Investigator(make_poster(app.client, channel_id))
            log.info("alert investigations post to %s (%s)", settings.alert_channel, channel_id)
        else:
            log.warning("alert channel %r not found; alert investigations disabled", settings.alert_channel)
    else:
        log.warning("ALERT_WEBHOOK_TOKEN or ALERT_CHANNEL unset; alert investigations disabled")

    await server.start(investigator)
    handler = AsyncSocketModeHandler(app, settings.slack_app_token)
    await handler.connect_async()
    log.info("connected to Slack (Socket Mode)")
    await asyncio.Event().wait()  # run forever
