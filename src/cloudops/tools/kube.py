"""Kubernetes + Argo CD (read via the Kubernetes API; Argo CD apps are CRs).

RBAC for the pod's ServiceAccount allows get/list on these kinds only and no
Secrets or ConfigMaps, so even a bug here can't read or change anything else.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from claude_agent_sdk import tool
from kubernetes import client, config
from kubernetes.client.rest import ApiException

from ..config import settings
from ..guardrails import untrusted, valid_k8s_name
from ._result import err, ok


@lru_cache(maxsize=1)
def _api() -> client.ApiClient:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()  # local development
    return client.ApiClient()


def core() -> client.CoreV1Api:
    return client.CoreV1Api(_api())


def apps() -> client.AppsV1Api:
    return client.AppsV1Api(_api())


def custom() -> client.CustomObjectsApi:
    return client.CustomObjectsApi(_api())


def _age(ts: datetime | None) -> str:
    if not ts:
        return "?"
    s = int((datetime.now(UTC) - ts).total_seconds())
    return f"{s // 86400}d" if s >= 86400 else f"{s // 3600}h" if s >= 3600 else f"{s // 60}m"


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw), None
    except ApiException as e:
        return None, f"Kubernetes API {e.status}: {e.reason}"


def _ns_arg(args: dict[str, Any], key: str = "namespace") -> tuple[str | None, str | None]:
    ns = args.get(key)
    if ns in (None, "", "all"):
        return None, None
    if not valid_k8s_name(ns):
        return None, f"Invalid namespace '{ns}'"
    return ns, None


# ----------------------------- Argo CD ---------------------------------------
def _app_summary(a: dict[str, Any]) -> dict[str, Any]:
    st = a.get("status", {})
    op = st.get("operationState") or {}
    return {
        "name": a["metadata"]["name"],
        "project": a["spec"].get("project"),
        "path": (a["spec"].get("source") or {}).get("path"),
        "destination_namespace": a["spec"].get("destination", {}).get("namespace"),
        "auto_sync": bool((a["spec"].get("syncPolicy") or {}).get("automated")),
        "sync": st.get("sync", {}).get("status"),
        "health": st.get("health", {}).get("status"),
        "revision": (st.get("sync", {}).get("revision") or "")[:7],
        "last_operation": {"phase": op.get("phase"), "message": (op.get("message") or "")[:300], "finished": op.get("finishedAt")}
        if op
        else None,
        "conditions": [{"type": c.get("type"), "message": (c.get("message") or "")[:300]} for c in st.get("conditions") or []],
    }


@tool(
    "argocd_list_applications",
    "List all Argo CD applications with sync status, health, revision, last sync operation and conditions.",
    {"type": "object", "properties": {}, "additionalProperties": False},
)
async def argocd_list_applications(args: dict[str, Any]) -> dict[str, Any]:
    res, e = await _run(
        custom().list_namespaced_custom_object, "argoproj.io", "v1alpha1", settings.argocd_namespace, "applications"
    )
    if e:
        return err(e)
    return ok(untrusted("argocd:applications", json.dumps([_app_summary(a) for a in res["items"]], indent=1)))


@tool(
    "argocd_get_application",
    "Details for one Argo CD application: summary plus every managed resource that is not Synced/Healthy, "
    "and the last 3 sync history entries.",
    {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False},
)
async def argocd_get_application(args: dict[str, Any]) -> dict[str, Any]:
    name = args["name"]
    if not valid_k8s_name(name):
        return err(f"Invalid application name '{name}'")
    a, e = await _run(
        custom().get_namespaced_custom_object, "argoproj.io", "v1alpha1", settings.argocd_namespace, "applications", name
    )
    if e:
        return err(e)
    st = a.get("status", {})
    bad = [
        {
            "kind": r.get("kind"),
            "namespace": r.get("namespace"),
            "name": r.get("name"),
            "sync": r.get("status"),
            "health": (r.get("health") or {}).get("status"),
            "message": ((r.get("health") or {}).get("message") or "")[:300],
        }
        for r in st.get("resources") or []
        if r.get("status") != "Synced" or (r.get("health") or {}).get("status") not in (None, "Healthy")
    ]
    history = [
        {"revision": (h.get("revision") or "")[:7], "deployed_at": h.get("deployedAt")} for h in (st.get("history") or [])[-3:]
    ]
    body = {"summary": _app_summary(a), "unhealthy_or_out_of_sync_resources": bad, "history": history}
    return ok(untrusted(f"argocd:{name}", json.dumps(body, indent=1)))


# ----------------------------- Cluster ---------------------------------------
def _pod_row(p: client.V1Pod) -> dict[str, Any]:
    statuses = p.status.container_statuses or []
    waiting = [cs.state.waiting.reason for cs in statuses if cs.state and cs.state.waiting]
    last = [cs.last_state.terminated.reason for cs in statuses if cs.last_state and cs.last_state.terminated]
    return {
        "namespace": p.metadata.namespace,
        "name": p.metadata.name,
        "phase": p.status.phase,
        "ready": f"{sum(1 for cs in statuses if cs.ready)}/{len(statuses)}",
        "restarts": sum(cs.restart_count for cs in statuses),
        "waiting_reason": waiting or None,
        "last_terminated_reason": last or None,
        "node": p.spec.node_name,
        "age": _age(p.metadata.creation_timestamp),
    }


def _unhealthy(row: dict[str, Any]) -> bool:
    ready, total = row["ready"].split("/")
    return (
        row["phase"] not in ("Running", "Succeeded")
        or (row["phase"] == "Running" and ready != total)
        or row["restarts"] > 0
        or bool(row["waiting_reason"])
    )


@tool(
    "cluster_overview",
    "EKS cluster health at a glance: nodes (Ready, pressure conditions, kubelet version, capacity) and "
    "pod counts per phase, plus every pod that is not healthy (not ready, restarting, waiting).",
    {"type": "object", "properties": {}, "additionalProperties": False},
)
async def cluster_overview(args: dict[str, Any]) -> dict[str, Any]:
    nodes, e1 = await _run(core().list_node)
    pods, e2 = await _run(core().list_pod_for_all_namespaces)
    if e1 or e2:
        return err(e1 or e2)
    node_rows = []
    for n in nodes.items:
        conds = {c.type: c.status for c in n.status.conditions or []}
        node_rows.append(
            {
                "name": n.metadata.name,
                "ready": conds.get("Ready"),
                "pressure": [t for t in ("MemoryPressure", "DiskPressure", "PIDPressure") if conds.get(t) == "True"],
                "instance_type": n.metadata.labels.get("node.kubernetes.io/instance-type"),
                "zone": n.metadata.labels.get("topology.kubernetes.io/zone"),
                "kubelet": n.status.node_info.kubelet_version,
                "allocatable": {"cpu": n.status.allocatable.get("cpu"), "memory": n.status.allocatable.get("memory")},
                "age": _age(n.metadata.creation_timestamp),
            }
        )
    rows = [_pod_row(p) for p in pods.items]
    phases: dict[str, int] = {}
    for r in rows:
        phases[r["phase"]] = phases.get(r["phase"], 0) + 1
    body = {
        "cluster": settings.cluster_name,
        "nodes": node_rows,
        "pod_phases": phases,
        "unhealthy_pods": [r for r in rows if _unhealthy(r)],
    }
    return ok(untrusted("k8s:overview", json.dumps(body, indent=1)))


@tool(
    "list_pods",
    "List pods in a namespace (or 'all') with phase, readiness, restarts and waiting/terminated reasons.",
    {
        "type": "object",
        "properties": {
            "namespace": {"type": "string", "default": "all"},
            "only_unhealthy": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
)
async def list_pods(args: dict[str, Any]) -> dict[str, Any]:
    ns, e = _ns_arg(args)
    if e:
        return err(e)
    res, e = await (_run(core().list_namespaced_pod, ns) if ns else _run(core().list_pod_for_all_namespaces))
    if e:
        return err(e)
    rows = [_pod_row(p) for p in res.items]
    if args.get("only_unhealthy"):
        rows = [r for r in rows if _unhealthy(r)]
    return ok(untrusted(f"k8s:pods:{ns or 'all'}", json.dumps(rows[:200], indent=1)))


@tool(
    "list_workloads",
    "Deployments and StatefulSets in a namespace (or 'all') with desired vs ready replicas, images and rollout state.",
    {"type": "object", "properties": {"namespace": {"type": "string", "default": "all"}}, "additionalProperties": False},
)
async def list_workloads(args: dict[str, Any]) -> dict[str, Any]:
    ns, e = _ns_arg(args)
    if e:
        return err(e)
    a = apps()
    deps, e1 = await (_run(a.list_namespaced_deployment, ns) if ns else _run(a.list_deployment_for_all_namespaces))
    sts, e2 = await (_run(a.list_namespaced_stateful_set, ns) if ns else _run(a.list_stateful_set_for_all_namespaces))
    if e1 or e2:
        return err(e1 or e2)
    rows = []
    for kind, items in (("Deployment", deps.items), ("StatefulSet", sts.items)):
        for w in items:
            rows.append(
                {
                    "kind": kind,
                    "namespace": w.metadata.namespace,
                    "name": w.metadata.name,
                    "desired": w.spec.replicas,
                    "ready": w.status.ready_replicas or 0,
                    "updated": w.status.updated_replicas or 0,
                    "images": [c.image for c in w.spec.template.spec.containers],
                    "conditions": [{"type": c.type, "status": c.status, "reason": c.reason} for c in (w.status.conditions or [])]
                    if kind == "Deployment"
                    else None,
                }
            )
    return ok(untrusted(f"k8s:workloads:{ns or 'all'}", json.dumps(rows, indent=1)))


@tool(
    "get_events",
    "Recent Kubernetes events in a namespace (or 'all'), newest first. Warnings only by default. "
    "Optionally filter to one object name (e.g. a pod).",
    {
        "type": "object",
        "properties": {
            "namespace": {"type": "string", "default": "all"},
            "object_name": {"type": "string"},
            "warnings_only": {"type": "boolean", "default": True},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 40},
        },
        "additionalProperties": False,
    },
)
async def get_events(args: dict[str, Any]) -> dict[str, Any]:
    ns, e = _ns_arg(args)
    if e:
        return err(e)
    obj = args.get("object_name")
    if obj and not valid_k8s_name(obj):
        return err(f"Invalid object name '{obj}'")
    res, e = await (_run(core().list_namespaced_event, ns) if ns else _run(core().list_event_for_all_namespaces))
    if e:
        return err(e)
    items = res.items
    if args.get("warnings_only", True):
        items = [ev for ev in items if ev.type == "Warning"]
    if obj:
        items = [ev for ev in items if ev.involved_object and ev.involved_object.name == obj]
    epoch = datetime.min.replace(tzinfo=UTC)
    items.sort(key=lambda ev: ev.last_timestamp or ev.event_time or ev.metadata.creation_timestamp or epoch, reverse=True)
    rows = [
        {
            "namespace": ev.metadata.namespace,
            "type": ev.type,
            "reason": ev.reason,
            "object": f"{ev.involved_object.kind}/{ev.involved_object.name}",
            "count": ev.count,
            "last_seen": _age(ev.last_timestamp or ev.event_time),
            "message": (ev.message or "")[:400],
        }
        for ev in items[: int(args.get("limit", 40))]
    ]
    return ok(untrusted(f"k8s:events:{ns or 'all'}", json.dumps(rows, indent=1)))


@tool(
    "get_pod_logs",
    "Last lines of a pod's logs (max 200). Set previous=true for the crashed previous container. "
    "Secrets in the output are redacted.",
    {
        "type": "object",
        "properties": {
            "namespace": {"type": "string"},
            "pod": {"type": "string"},
            "container": {"type": "string"},
            "tail": {"type": "integer", "minimum": 1, "maximum": 200, "default": 80},
            "previous": {"type": "boolean", "default": False},
        },
        "required": ["namespace", "pod"],
        "additionalProperties": False,
    },
)
async def get_pod_logs(args: dict[str, Any]) -> dict[str, Any]:
    ns, pod, container = args["namespace"], args["pod"], args.get("container")
    if not all(valid_k8s_name(x) for x in (ns, pod)) or (container and not valid_k8s_name(container)):
        return err("Invalid namespace/pod/container name")
    kw: dict[str, Any] = {"tail_lines": min(int(args.get("tail", 80)), 200), "previous": bool(args.get("previous"))}
    if container:
        kw["container"] = container
    text, e = await _run(core().read_namespaced_pod_log, pod, ns, **kw)
    if e:
        return err(e)
    return ok(untrusted(f"k8s:logs:{ns}/{pod}", text or "(no output)", limit=16_000))


TOOLS = [argocd_list_applications, argocd_get_application, cluster_overview, list_pods, list_workloads, get_events, get_pod_logs]
