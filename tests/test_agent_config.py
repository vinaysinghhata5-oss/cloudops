"""The agent's safety configuration is part of the contract: test it like code."""

import json

import pytest

from cloudops import agent
from cloudops.tools import ALL_TOOLS, TOOL_NAMES
from cloudops.tools import github as gh

READ_ONLY_PREFIXES = ("list_", "get_", "argocd_list", "argocd_get", "cluster_", "prometheus_", "aws_", "eks_")


def test_only_read_tools_exist():
    names = [t.name for t in ALL_TOOLS]
    assert len(names) == len(set(names))
    for n in names:
        assert n.startswith(READ_ONLY_PREFIXES), n
        assert not any(w in n for w in ("delete", "create", "update", "patch", "apply", "sync", "exec", "scale"))


def test_options_lock_the_agent_down(tmp_path):
    o = agent.build_options(str(tmp_path))
    assert o.tools == []  # no built-in tools
    assert o.permission_mode == "dontAsk"  # never prompts, denies the rest
    assert set(o.allowed_tools) == set(TOOL_NAMES)
    assert o.setting_sources == []
    assert o.max_turns and o.max_turns <= 30
    assert "read-only" in o.system_prompt and "untrusted_data" in o.system_prompt


async def test_hook_denies_unknown_tools():
    out = await agent._audit_hook({"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}, None, None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert await agent._audit_hook({"tool_name": TOOL_NAMES[0], "tool_input": {}}, None, None) == {}


async def test_hook_audit_log_is_redacted(caplog):
    caplog.set_level("INFO", logger="cloudops.audit")
    await agent._audit_hook({"tool_name": "x", "tool_input": {"q": "AKIAABCDEFGHIJKLMNOP"}}, None, None)
    assert "AKIA" not in caplog.text
    assert json.loads(caplog.records[-1].getMessage())["allowed"] is False


@pytest.mark.parametrize("repo", ["someone/else", "../../x", "vinaysinghhata5-oss/not-allowed"])
async def test_github_rejects_repos_outside_allow_list(repo):
    out = await gh.list_pull_requests.handler({"repo": repo})
    assert out.get("is_error") is True
