"""GitHub: read pull requests from an allow-listed set of repos (GET only)."""

from __future__ import annotations

import json
from typing import Any

import httpx
from claude_agent_sdk import tool

from ..config import settings
from ..guardrails import untrusted, valid_repo
from ._result import err, ok

API = "https://api.github.com"


def _client() -> httpx.AsyncClient:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cloudops-bot"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    return httpx.AsyncClient(base_url=API, headers=headers, timeout=20.0)


def _check_repo(repo: str) -> str | None:
    if not valid_repo(repo) or repo not in settings.github_repos:
        return f"Repo '{repo}' is not in my allow-list: {', '.join(settings.github_repos)}"
    return None


@tool(
    "list_pull_requests",
    "List pull requests in one allow-listed GitHub repo (owner/name). Returns number, title, "
    "author, branch, draft flag, created/updated time.",
    {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "owner/name"},
            "state": {"type": "string", "enum": ["open", "closed", "all"], "default": "open"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
        },
        "required": ["repo"],
        "additionalProperties": False,
    },
)
async def list_pull_requests(args: dict[str, Any]) -> dict[str, Any]:
    repo = args["repo"]
    if msg := _check_repo(repo):
        return err(msg)
    async with _client() as gh:
        r = await gh.get(
            f"/repos/{repo}/pulls", params={"state": args.get("state", "open"), "per_page": min(int(args.get("limit", 10)), 20)}
        )
    if r.status_code != 200:
        return err(f"GitHub returned {r.status_code}")
    prs = [
        {
            "number": p["number"],
            "title": p["title"],
            "author": p["user"]["login"],
            "branch": p["head"]["ref"],
            "draft": p.get("draft"),
            "state": p["state"],
            "merged": bool(p.get("merged_at")),
            "created": p["created_at"],
            "updated": p["updated_at"],
        }
        for p in r.json()
    ]
    return ok(untrusted(f"github:{repo}/pulls", json.dumps(prs, indent=1)))


@tool(
    "get_pull_request",
    "Fetch one pull request for review: description, changed files with their diffs (capped), "
    "CI check results for the head commit, and existing reviews.",
    {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "owner/name"},
            "number": {"type": "integer", "minimum": 1},
        },
        "required": ["repo", "number"],
        "additionalProperties": False,
    },
)
async def get_pull_request(args: dict[str, Any]) -> dict[str, Any]:
    repo, number = args["repo"], int(args["number"])
    if msg := _check_repo(repo):
        return err(msg)
    async with _client() as gh:
        pr = await gh.get(f"/repos/{repo}/pulls/{number}")
        if pr.status_code != 200:
            return err(f"PR #{number} not found in {repo} (HTTP {pr.status_code})")
        p = pr.json()
        files = await gh.get(f"/repos/{repo}/pulls/{number}/files", params={"per_page": 100})
        checks = await gh.get(f"/repos/{repo}/commits/{p['head']['sha']}/check-runs", params={"per_page": 50})
        reviews = await gh.get(f"/repos/{repo}/pulls/{number}/reviews")

    header = {
        "number": number,
        "title": p["title"],
        "author": p["user"]["login"],
        "state": p["state"],
        "merged": p.get("merged"),
        "base": p["base"]["ref"],
        "head": p["head"]["ref"],
        "additions": p["additions"],
        "deletions": p["deletions"],
        "changed_files": p["changed_files"],
        "mergeable_state": p.get("mergeable_state"),
    }
    check_list = [
        {"name": c["name"], "status": c["status"], "conclusion": c["conclusion"]}
        for c in (checks.json().get("check_runs", []) if checks.status_code == 200 else [])
    ]
    review_list = [
        {"user": rv["user"]["login"], "state": rv["state"]} for rv in (reviews.json() if reviews.status_code == 200 else [])
    ]

    parts = [
        "PR: " + json.dumps(header),
        "Description:\n" + (p.get("body") or "(none)"),
        "Checks: " + json.dumps(check_list),
        "Reviews: " + json.dumps(review_list),
        "Files and diffs:",
    ]
    budget = 40_000  # keep the whole diff bounded
    for f in files.json() if files.status_code == 200 else []:
        patch = f.get("patch") or "(binary or too large; no patch)"
        entry = f"--- {f['filename']} ({f['status']}, +{f['additions']}/-{f['deletions']})\n{patch}"
        if len(entry) > budget:
            parts.append(f"--- {f['filename']} ... remaining diffs omitted (size cap)")
            break
        budget -= len(entry)
        parts.append(entry)
    return ok(untrusted(f"github:{repo}#{number}", "\n\n".join(parts), limit=60_000))


TOOLS = [list_pull_requests, get_pull_request]
