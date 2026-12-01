"""All tools cloudops can use. Every one is read-only."""

from claude_agent_sdk import create_sdk_mcp_server

from . import aws, github, kube, prom

SERVER_NAME = "cloudops"
ALL_TOOLS = [*github.TOOLS, *kube.TOOLS, *prom.TOOLS, *aws.TOOLS]

# Fully-qualified names as the agent sees them; this is the complete allow-list.
TOOL_NAMES = [f"mcp__{SERVER_NAME}__{t.name}" for t in ALL_TOOLS]


def build_server():
    return create_sdk_mcp_server(name=SERVER_NAME, version="1.0.0", tools=ALL_TOOLS)
