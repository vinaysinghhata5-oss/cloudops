"""Runtime settings, all from environment variables (set by the Deployment)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _csv(name: str, default: str = "") -> tuple[str, ...]:
    raw = os.environ.get(name, default)
    return tuple(x.strip() for x in raw.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    # Slack. Socket Mode: the pod dials out to Slack, nothing is exposed.
    slack_bot_token: str = field(default_factory=lambda: os.environ.get("SLACK_BOT_TOKEN", ""))
    slack_app_token: str = field(default_factory=lambda: os.environ.get("SLACK_APP_TOKEN", ""))
    # Who may ask. Empty user list = nobody (fail closed). Empty channel list = any channel the bot is in.
    allowed_users: tuple[str, ...] = field(default_factory=lambda: _csv("ALLOWED_SLACK_USERS"))
    allowed_channels: tuple[str, ...] = field(default_factory=lambda: _csv("ALLOWED_SLACK_CHANNELS"))

    # What it may look at.
    github_repos: tuple[str, ...] = field(
        default_factory=lambda: _csv(
            "GITHUB_REPOS",
            "vinaysinghhata5-oss/eks-production-platform,"
            "vinaysinghhata5-oss/ecommerce-app,"
            "vinaysinghhata5-oss/ecommerce-gitops,"
            "vinaysinghhata5-oss/cloudops",
        )
    )
    github_token: str = field(default_factory=lambda: os.environ.get("GITHUB_TOKEN", ""))  # optional, read-only
    prometheus_url: str = field(
        default_factory=lambda: os.environ.get("PROMETHEUS_URL", "http://kube-prometheus-stack-prometheus.monitoring.svc:9090")
    )
    argocd_namespace: str = field(default_factory=lambda: os.environ.get("ARGOCD_NAMESPACE", "argocd"))
    aws_region: str = field(default_factory=lambda: os.environ.get("AWS_REGION", "us-east-1"))
    cluster_name: str = field(default_factory=lambda: os.environ.get("CLUSTER_NAME", "eksprod-dev"))

    # Model and limits.
    model: str = field(default_factory=lambda: os.environ.get("CLOUDOPS_MODEL", "claude-opus-5-5"))
    effort: str = field(default_factory=lambda: os.environ.get("CLOUDOPS_EFFORT", "medium"))
    max_turns: int = field(default_factory=lambda: int(os.environ.get("CLOUDOPS_MAX_TURNS", "15")))
    timeout_s: int = field(default_factory=lambda: int(os.environ.get("CLOUDOPS_TIMEOUT_S", "240")))
    max_question_chars: int = 2000
    rate_limit_per_hour: int = field(default_factory=lambda: int(os.environ.get("CLOUDOPS_RATE_PER_HOUR", "20")))

    # Alert auto-investigation (Alertmanager webhook -> investigate -> post to Slack).
    http_port: int = field(default_factory=lambda: int(os.environ.get("HTTP_PORT", "8080")))
    alert_webhook_token: str = field(default_factory=lambda: os.environ.get("ALERT_WEBHOOK_TOKEN", ""))
    alert_channel: str = field(default_factory=lambda: os.environ.get("ALERT_CHANNEL", "infra"))  # name or ID
    alert_max_per_hour: int = field(default_factory=lambda: int(os.environ.get("ALERT_MAX_PER_HOUR", "4")))
    alert_dedupe_seconds: int = field(default_factory=lambda: int(os.environ.get("ALERT_DEDUPE_SECONDS", "14400")))


settings = Settings()
