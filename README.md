# cloudops

A **read-only SRE agent in Slack** for the `eksprod` platform. Mention it and it investigates with
real data, then answers in the thread:

```
@cloudops review PR 3 in ecommerce-gitops
@cloudops is everything in Argo CD healthy?
@cloudops why is ecommerce-dev degraded?
@cloudops any incidents right now?
@cloudops what did AWS cost this week, and what can I turn off?
```

Built on the **Claude Agent SDK** (`claude-opus-5-5`), deployed to EKS by **Argo CD**.

```mermaid
flowchart LR
  you((You in Slack)) -- "@cloudops …" --> slack[Slack]
  slack <-- "Socket Mode (outbound only)" --> pod
  subgraph EKS["EKS · namespace cloudops"]
    pod[cloudops pod<br/>Agent SDK + 14 read-only tools]
  end
  pod -- "get/list (ClusterRole cloudops-readonly)" --> k8s[(Kubernetes API<br/>pods · events · logs · Argo CD Applications)]
  pod -- "HTTP GET" --> prom[(Prometheus<br/>alerts · PromQL)]
  pod -- "Pod Identity, read-only IAM" --> aws[(Cost Explorer · EC2 · ELB · EKS)]
  pod -- "GET, allow-listed repos" --> gh[(GitHub PRs · checks)]
  pod -- HTTPS --> claude[(Claude)]
  gitops[ecommerce-gitops<br/>apps/cloudops] -. Argo CD sync .-> pod
```

## Tools (all read-only)

| Area | Tools |
|---|---|
| PR review | `list_pull_requests`, `get_pull_request` (description, diffs, CI checks, reviews) |
| Argo CD | `argocd_list_applications`, `argocd_get_application` (out-of-sync / unhealthy resources, history) |
| EKS | `cluster_overview`, `list_pods`, `list_workloads`, `get_events`, `get_pod_logs`, `eks_cluster_details` |
| Incidents | `prometheus_alerts`, `prometheus_query` |
| Cost | `aws_cost_by_service`, `aws_running_resources` |

## Guardrails (defence in depth)

Each layer holds on its own, even if the model is tricked:

| Layer | Control |
|---|---|
| Who | Only Slack user IDs in `ALLOWED_SLACK_USERS` (empty = refuse everyone); optional channel allow-list; 20 questions/hour per user |
| Agent | `tools=[]` (no Bash/Read/Write/Web built-ins), only the 14 tools above (`allowed_tools` + `permission_mode="dontAsk"`), a `PreToolUse` hook that denies anything else and audit-logs every call, `setting_sources=[]`, 15-turn and 240 s limits |
| Inputs | Every tool validates names (no paths/selectors/URLs); GitHub restricted to 4 repos; PromQL ≤ 500 chars; logs ≤ 200 lines |
| Data | Tool output is size-capped, secret-redacted (AWS keys, Slack/GitHub/Claude tokens, JWTs, private keys, `*PASSWORD=`…) and wrapped as `<untrusted_data>` (prompt-injection: a PR or log line is data, not instructions) |
| Reply | Redacted again before posting; capped to one Slack message |
| Kubernetes | ClusterRole `cloudops-readonly`: get/list only; **no** Secrets, ConfigMaps, exec, port-forward, or writes. Owned by Terraform, not GitOps |
| AWS | IAM role via Pod Identity (no keys): Describe/List/Get-cost only, plus explicit **Deny** on secrets, parameters, KMS decrypt, object/table/log reads, `iam:*`, `sts:AssumeRole` |
| Network | NetworkPolicy: **no ingress**; egress only DNS, Prometheus, Pod Identity agent, HTTPS |
| Pod | non-root, read-only root FS, all capabilities dropped, seccomp, PSA `restricted` namespace |

It never changes anything. When a fix needs an action, it suggests the command or PR for a human.

## Where things live

| What | Where |
|---|---|
| Code, tests, image build | this repo → `ghcr.io/vinaysinghhata5-oss/cloudops:sha-<commit>` (pushed with the run's `GITHUB_TOKEN`) |
| Deployment, ServiceAccount, NetworkPolicy, config | `ecommerce-gitops/apps/cloudops` (Argo CD app `cloudops`, project `platform-tools`) |
| Namespace, ClusterRole, IAM role, Pod Identity, `cloudops-secrets` | `eks-production-platform/terraform/addons/cloudops.tf` |

## Credentials

Set as GitHub secrets on `eks-production-platform` (Terraform writes them to `cloudops/cloudops-secrets`):

| Secret | From |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token` (Claude subscription; personal use: keep `ALLOWED_SLACK_USERS` to yourself). An `ANTHROPIC_API_KEY` works the same way |
| `CLOUDOPS_SLACK_BOT_TOKEN` | Slack app → OAuth & Permissions → Bot User OAuth Token (`xoxb-…`) |
| `CLOUDOPS_SLACK_APP_TOKEN` | Slack app → Basic Information → App-Level Token with `connections:write` (`xapp-…`) |

Slack app: Socket Mode on; bot scopes `app_mentions:read`, `chat:write`; event subscription `app_mention`.

CI on this repo needs only `GITOPS_DEPLOY_KEY` (write deploy key on `ecommerce-gitops`); images go to GHCR with the built-in token.

## Local development

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q && .venv/bin/ruff check src tests
# One question from the terminal, using your kubeconfig + AWS credentials:
PROMETHEUS_URL=http://localhost:9090 .venv/bin/python -m cloudops ask "is argo cd healthy?"
```
