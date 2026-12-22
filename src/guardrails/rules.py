"""One function per risk. Each compares the live state with the baseline and returns findings.

Rules read the current state instead of trusting the event, so a fix that triggers its own event
finds nothing left to do and the loop ends.
"""

import ipaddress
import json
from collections.abc import Callable
from dataclasses import dataclass

from botocore.exceptions import ClientError

ADMIN_PORTS = {22: "SSH", 3389: "RDP", 1433: "SQL Server", 1521: "Oracle", 3306: "MySQL",
               5432: "PostgreSQL", 5439: "Redshift"}  # fmt: skip


@dataclass
class Finding:
    rule: str
    resource: str
    detail: str
    fix: Callable[[], object]


def _get(call: Callable, missing_code: str, **kwargs) -> dict:
    """Call AWS, treating 'this setting does not exist' as empty."""
    try:
        return call(**kwargs)
    except ClientError as err:
        if err.response["Error"]["Code"] == missing_code:
            return {}
        raise


def check_public_access(s3, bucket: str) -> list[Finding]:
    wanted = {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": True,
        "RestrictPublicBuckets": True,
    }
    live = _get(s3.get_public_access_block, "NoSuchPublicAccessBlockConfiguration", Bucket=bucket)
    if live.get("PublicAccessBlockConfiguration") == wanted:
        return []
    return [
        Finding(
            "s3-public-access",
            bucket,
            "Block Public Access is not fully on",
            lambda: s3.put_public_access_block(
                Bucket=bucket, PublicAccessBlockConfiguration=wanted
            ),
        )
    ]


def check_encryption(s3, bucket: str, kms_key: str) -> list[Finding]:
    live = _get(
        s3.get_bucket_encryption, "ServerSideEncryptionConfigurationNotFoundError", Bucket=bucket
    )
    rules = live.get("ServerSideEncryptionConfiguration", {}).get("Rules", [])
    default = rules[0].get("ApplyServerSideEncryptionByDefault", {}) if rules else {}
    if default.get("SSEAlgorithm") == "aws:kms" and default.get("KMSMasterKeyID") == kms_key:
        return []
    config = {
        "Rules": [
            {
                "ApplyServerSideEncryptionByDefault": {
                    "SSEAlgorithm": "aws:kms",
                    "KMSMasterKeyID": kms_key,
                },
                "BucketKeyEnabled": True,
            }
        ]
    }
    return [
        Finding(
            "s3-encryption",
            bucket,
            f"default encryption is {default.get('SSEAlgorithm', 'unset')}, not the lake's KMS key",
            lambda: s3.put_bucket_encryption(
                Bucket=bucket, ServerSideEncryptionConfiguration=config
            ),
        )
    ]


def check_versioning(s3, bucket: str) -> list[Finding]:
    status = s3.get_bucket_versioning(Bucket=bucket).get("Status", "never enabled")
    if status == "Enabled":
        return []
    return [
        Finding(
            "s3-versioning",
            bucket,
            f"versioning is {status}",
            lambda: s3.put_bucket_versioning(
                Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
            ),
        )
    ]


def tls_statement(bucket: str) -> dict:
    return {
        "Sid": "DenyInsecureTransport",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:*",
        "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }


def _same_statement(a: dict, b: dict) -> bool:
    def norm(s: dict) -> dict:
        s = dict(s)
        for field in ("Action", "Resource"):
            value = s.get(field, [])
            s[field] = sorted([value] if isinstance(value, str) else value)
        if s.get("Principal") == {"AWS": "*"}:
            s["Principal"] = "*"
        return s

    return norm(a) == norm(b)


def check_tls_policy(s3, bucket: str) -> list[Finding]:
    live = _get(s3.get_bucket_policy, "NoSuchBucketPolicy", Bucket=bucket)
    policy = json.loads(live.get("Policy") or '{"Version": "2012-10-17", "Statement": []}')
    statements = policy["Statement"]
    if isinstance(statements, dict):
        statements = [statements]
    wanted = tls_statement(bucket)
    if any(_same_statement(s, wanted) for s in statements):
        return []
    # Keep everyone else's statements and replace only ours.
    policy["Statement"] = [s for s in statements if s.get("Sid") != wanted["Sid"]] + [wanted]
    return [
        Finding(
            "s3-tls-only",
            bucket,
            "bucket policy does not require encrypted connections",
            lambda: s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy)),
        )
    ]


def is_open_to_internet(cidr: str) -> bool:
    """Very wide ranges count too: 0.0.0.0/1 plus 128.0.0.0/1 equals the whole internet."""
    net = ipaddress.ip_network(cidr, strict=False)
    return net.prefixlen < (8 if net.version == 4 else 16)


def exposed_admin_ports(rule: dict) -> list[str]:
    protocol = rule["IpProtocol"]
    if protocol == "-1":
        return ["all ports"]
    if protocol not in ("tcp", "6"):
        return []
    low, high = rule.get("FromPort", 0), rule.get("ToPort", 65535)
    return [f"{name} ({port})" for port, name in ADMIN_PORTS.items() if low <= port <= high]


def check_security_group(ec2, group_id: str, project: str) -> list[Finding]:
    group = ec2.describe_security_groups(GroupIds=[group_id])["SecurityGroups"][0]
    tags = {t["Key"]: t["Value"] for t in group.get("Tags", [])}
    if tags.get("Project") != project:
        return []  # not ours: never touch another team's firewall

    findings = []
    pages = ec2.get_paginator("describe_security_group_rules").paginate(
        Filters=[{"Name": "group-id", "Values": [group_id]}]
    )
    for rule in (r for page in pages for r in page["SecurityGroupRules"]):
        cidr = rule.get("CidrIpv4") or rule.get("CidrIpv6")
        if rule["IsEgress"] or not cidr or not is_open_to_internet(cidr):
            continue
        ports = exposed_admin_ports(rule)
        if ports:
            rule_id = rule["SecurityGroupRuleId"]
            findings.append(
                Finding(
                    "sg-open-admin-port",
                    group_id,
                    f"{', '.join(ports)} open to {cidr}",
                    lambda rule_id=rule_id: ec2.revoke_security_group_ingress(
                        GroupId=group_id, SecurityGroupRuleIds=[rule_id]
                    ),
                )
            )
    return findings


def check_bucket(s3, bucket: str, kms_key: str) -> list[Finding]:
    return [
        *check_public_access(s3, bucket),
        *check_encryption(s3, bucket, kms_key),
        *check_versioning(s3, bucket),
        *check_tls_policy(s3, bucket),
    ]
