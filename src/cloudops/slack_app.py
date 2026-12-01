"""Slack front end: answers @cloudops mentions in a thread (Socket Mode, no public endpoint)."""

from __future__ import annotations

import json
import logging
import re

from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from . import agent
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
        if refusal is None and not limiter.allow(user):
            refusal = f"Rate limit: max {settings.rate_limit_per_hour} questions per hour."
        if refusal:
            await say(text=refusal, thread_ts=thread)
            return

        placeholder = await say(text=":mag: Looking into it…", thread_ts=thread)
        answer = await agent.ask(question, requester=user)
        # Slack's limit is 40k chars per message; stay well under it.
        await client.chat_update(channel=channel, ts=placeholder["ts"], text=cap(redact(answer), 3900))

    @app.event("message")
    async def ignore_other_messages():  # the bot only acts on explicit mentions
        return

    return app


async def run() -> None:
    if not (settings.slack_bot_token and settings.slack_app_token):
        raise SystemExit("SLACK_BOT_TOKEN and SLACK_APP_TOKEN must be set")
    if not settings.allowed_users:
        log.warning("ALLOWED_SLACK_USERS is empty: every request will be refused")
    handler = AsyncSocketModeHandler(build_app(), settings.slack_app_token)
    await handler.start_async()
