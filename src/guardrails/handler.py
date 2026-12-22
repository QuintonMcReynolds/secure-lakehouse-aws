"""Lambda entry point.

Two triggers: an EventBridge event within minutes of a risky API call, and a daily sweep of every
lake bucket and tagged security group, in case an event was missed.
"""

import json
import os

import boto3

from .rules import Finding, check_bucket, check_security_group


class RemediationFailed(Exception):
    """Raised at the end so Lambda retries, then sends the event to the dead-letter queue."""


def find(event: dict, buckets: list[str], kms_key: str, project: str) -> list[Finding]:
    s3, ec2 = boto3.client("s3"), boto3.client("ec2")

    if "eventSource" not in event.get("detail", {}):  # scheduled sweep
        findings = [f for b in buckets for f in check_bucket(s3, b, kms_key)]
        pages = ec2.get_paginator("describe_security_groups").paginate(
            Filters=[{"Name": "tag:Project", "Values": [project]}]
        )
        for group in (g for page in pages for g in page["SecurityGroups"]):
            findings += check_security_group(ec2, group["GroupId"], project)
        return findings

    detail = event["detail"]
    if detail.get("errorCode"):
        return []  # the API call was refused, so nothing changed
    params = detail.get("requestParameters") or {}
    if detail["eventSource"] == "s3.amazonaws.com":
        bucket = params.get("bucketName")
        return check_bucket(s3, bucket, kms_key) if bucket in buckets else []
    if detail["eventSource"] == "ec2.amazonaws.com":
        group = params.get("groupId") or params.get("ModifySecurityGroupRulesRequest", {}).get(
            "GroupId"
        )
        return check_security_group(ec2, group, project) if group else []
    return []


def handler(event: dict, context=None) -> dict:
    enforce = os.environ.get("MODE", "audit") == "enforce"
    detail = event.get("detail", {})
    results = []
    for finding in find(
        event,
        os.environ["LAKE_BUCKETS"].split(","),
        os.environ["KMS_KEY_ARN"],
        os.environ["PROJECT"],
    ):
        result = {"rule": finding.rule, "resource": finding.resource, "detail": finding.detail}
        if enforce:
            try:
                finding.fix()
                result["status"] = "fixed"
            except Exception as err:  # one failed fix must not stop the others
                result |= {"status": "failed", "error": str(err)}
        else:
            result["status"] = "reported"
        results.append(result)

    report = {
        "trigger": detail.get("eventName", "scheduled-sweep"),
        "actor": detail.get("userIdentity", {}).get("arn", "unknown") if detail else "n/a",
        "results": results,
    }
    print(json.dumps(report))
    if results:
        boto3.client("sns").publish(
            TopicArn=os.environ["ALERT_TOPIC_ARN"],
            Subject=f"[{os.environ['PROJECT']}] {len(results)} guardrail finding(s)"[:100],
            Message=json.dumps(report, indent=2),
        )
    if any(r["status"] == "failed" for r in results):
        raise RemediationFailed(json.dumps(results))
    return report
