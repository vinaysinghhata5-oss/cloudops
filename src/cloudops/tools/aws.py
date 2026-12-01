"""AWS: cost and running resources (Describe/Get/List only).

Credentials come from EKS Pod Identity. The IAM role allows only the read
actions used here and explicitly denies secrets, parameters, KMS decrypt and
object reads, so even a compromised prompt can't read data through it.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from functools import cache
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from claude_agent_sdk import tool

from ..config import settings
from ..guardrails import untrusted
from ._result import err, ok


@cache
def _c(service: str, region: str | None = None):
    return boto3.client(service, region_name=region or settings.aws_region)


async def _call(fn, **kw):
    try:
        return await asyncio.to_thread(fn, **kw), None
    except (ClientError, BotoCoreError) as e:
        return None, f"AWS error: {e}"


@tool(
    "aws_cost_by_service",
    "AWS spend grouped by service for the last N days (1-90), daily or monthly, plus the total. "
    "Shows gross usage cost and credits separately. Cost Explorer data lags ~24h.",
    {
        "type": "object",
        "properties": {
            "days": {"type": "integer", "minimum": 1, "maximum": 90, "default": 7},
            "granularity": {"type": "string", "enum": ["DAILY", "MONTHLY"], "default": "DAILY"},
        },
        "additionalProperties": False,
    },
)
async def aws_cost_by_service(args: dict[str, Any]) -> dict[str, Any]:
    days = min(max(int(args.get("days", 7)), 1), 90)
    end = date.today()
    start = end - timedelta(days=days)
    res, e = await _call(
        _c("ce", "us-east-1").get_cost_and_usage,
        TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
        Granularity=args.get("granularity", "DAILY"),
        Metrics=["UnblendedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "RECORD_TYPE"}],
    )
    if e:
        return err(e)
    by_service: dict[str, float] = {}
    credits = 0.0
    periods = []
    for p in res["ResultsByTime"]:
        period_total = 0.0
        for g in p["Groups"]:
            service, record_type = g["Keys"]
            amt = float(g["Metrics"]["UnblendedCost"]["Amount"])
            if record_type == "Credit":
                credits += amt
                continue
            by_service[service] = by_service.get(service, 0.0) + amt
            period_total += amt
        periods.append({"start": p["TimePeriod"]["Start"], "usage_usd": round(period_total, 2)})
    top = sorted(by_service.items(), key=lambda kv: kv[1], reverse=True)
    body = {
        "window": f"{start} .. {end}",
        "gross_usage_usd": round(sum(by_service.values()), 2),
        "credits_usd": round(credits, 2),
        "by_service": [{"service": s, "usd": round(v, 2)} for s, v in top if v >= 0.01],
        "per_period": periods,
    }
    return ok(untrusted("aws:cost", json.dumps(body, indent=1)))


@tool(
    "aws_running_resources",
    "What is running and billing in the region: EKS clusters (version, support policy), EC2 instances, "
    "NAT gateways, load balancers, EBS volumes (flags unattached), Elastic IPs (flags unassociated). "
    "Use for cost waste and 'what is running?'.",
    {"type": "object", "properties": {}, "additionalProperties": False},
)
async def aws_running_resources(args: dict[str, Any]) -> dict[str, Any]:
    ec2, eks, elb = _c("ec2"), _c("eks"), _c("elbv2")
    results = await asyncio.gather(
        _call(eks.list_clusters),
        _call(ec2.describe_instances, Filters=[{"Name": "instance-state-name", "Values": ["pending", "running", "stopped"]}]),
        _call(ec2.describe_nat_gateways, Filter=[{"Name": "state", "Values": ["available", "pending"]}]),
        _call(elb.describe_load_balancers),
        _call(ec2.describe_volumes),
        _call(ec2.describe_addresses),
    )
    errors = [e for _, e in results if e]
    if errors:
        return err("; ".join(errors))
    (clusters, _), (inst, _), (nats, _), (lbs, _), (vols, _), (eips, _) = results

    cluster_rows = []
    for name in clusters["clusters"]:
        d, e = await _call(eks.describe_cluster, name=name)
        if d:
            c = d["cluster"]
            cluster_rows.append(
                {
                    "name": name,
                    "version": c.get("version"),
                    "status": c.get("status"),
                    "support_type": (c.get("upgradePolicy") or {}).get("supportType"),
                }
            )
    body = {
        "region": settings.aws_region,
        "eks_clusters": cluster_rows,
        "ec2_instances": [
            {
                "id": i["InstanceId"],
                "type": i["InstanceType"],
                "state": i["State"]["Name"],
                "lifecycle": i.get("InstanceLifecycle", "on-demand"),
                "launched": str(i["LaunchTime"])[:16],
                "name": next((t["Value"] for t in i.get("Tags", []) if t["Key"] == "Name"), None),
            }
            for r in inst["Reservations"]
            for i in r["Instances"]
        ],
        "nat_gateways": [{"id": n["NatGatewayId"], "state": n["State"]} for n in nats["NatGateways"]],
        "load_balancers": [
            {"name": lb["LoadBalancerName"], "type": lb["Type"], "scheme": lb["Scheme"], "state": lb["State"]["Code"]}
            for lb in lbs["LoadBalancers"]
        ],
        "ebs_volumes": [
            {
                "id": v["VolumeId"],
                "gb": v["Size"],
                "type": v["VolumeType"],
                "state": v["State"],
                "unattached": v["State"] == "available",
            }
            for v in vols["Volumes"]
        ],
        "elastic_ips": [{"ip": a.get("PublicIp"), "unassociated": "AssociationId" not in a} for a in eips["Addresses"]],
    }
    return ok(untrusted("aws:resources", json.dumps(body, indent=1, default=str)))


@tool(
    "eks_cluster_details",
    "Control-plane facts for the EKS cluster: version, support policy, endpoint access, logging, "
    "node groups (instance types, scaling, health issues) and add-ons (version, health issues).",
    {"type": "object", "properties": {}, "additionalProperties": False},
)
async def eks_cluster_details(args: dict[str, Any]) -> dict[str, Any]:
    eks, name = _c("eks"), settings.cluster_name
    d, e = await _call(eks.describe_cluster, name=name)
    if e:
        return err(e)
    c = d["cluster"]
    ngs, _ = await _call(eks.list_nodegroups, clusterName=name)
    adds, _ = await _call(eks.list_addons, clusterName=name)
    ng_rows = []
    for ng in (ngs or {}).get("nodegroups", []):
        x, _ = await _call(eks.describe_nodegroup, clusterName=name, nodegroupName=ng)
        if x:
            n = x["nodegroup"]
            ng_rows.append(
                {
                    "name": ng,
                    "status": n["status"],
                    "instance_types": n.get("instanceTypes"),
                    "capacity": n.get("capacityType"),
                    "scaling": n.get("scalingConfig"),
                    "version": n.get("version"),
                    "health_issues": n.get("health", {}).get("issues"),
                }
            )
    add_rows = []
    for ad in (adds or {}).get("addons", []):
        x, _ = await _call(eks.describe_addon, clusterName=name, addonName=ad)
        if x:
            a = x["addon"]
            add_rows.append(
                {
                    "name": ad,
                    "version": a.get("addonVersion"),
                    "status": a.get("status"),
                    "health_issues": a.get("health", {}).get("issues"),
                }
            )
    body = {
        "name": name,
        "version": c.get("version"),
        "platform_version": c.get("platformVersion"),
        "status": c.get("status"),
        "support_type": (c.get("upgradePolicy") or {}).get("supportType"),
        "endpoint_public": c.get("resourcesVpcConfig", {}).get("endpointPublicAccess"),
        "endpoint_private": c.get("resourcesVpcConfig", {}).get("endpointPrivateAccess"),
        "logging": [t for lg in c.get("logging", {}).get("clusterLogging", []) if lg.get("enabled") for t in lg.get("types", [])],
        "nodegroups": ng_rows,
        "addons": add_rows,
    }
    return ok(untrusted(f"aws:eks:{name}", json.dumps(body, indent=1, default=str)))


TOOLS = [aws_cost_by_service, aws_running_resources, eks_cluster_details]
