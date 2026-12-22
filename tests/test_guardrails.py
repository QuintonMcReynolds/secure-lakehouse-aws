import json

import boto3
import pytest
from moto import mock_aws

from guardrails import handler as h
from guardrails.rules import exposed_admin_ports, is_open_to_internet, tls_statement

KEY = "arn:aws:kms:us-east-1:123456789012:key/lake"
BUCKET = "lake-data"


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        s3, ec2, sns = (boto3.client(n) for n in ("s3", "ec2", "sns"))
        s3.create_bucket(Bucket=BUCKET)
        s3.create_bucket(Bucket="someone-elses")
        topic = sns.create_topic(Name="alerts")["TopicArn"]
        for key, value in {
            "MODE": "enforce",
            "LAKE_BUCKETS": BUCKET,
            "KMS_KEY_ARN": KEY,
            "PROJECT": "lake",
            "ALERT_TOPIC_ARN": topic,
        }.items():
            monkeypatch.setenv(key, value)
        yield s3, ec2


def event(source, name, **params):
    return {
        "detail": {
            "eventSource": source,
            "eventName": name,
            "requestParameters": params,
            "userIdentity": {"arn": "arn:aws:iam::123456789012:user/sam"},
        }
    }


def s3_event(bucket=BUCKET):
    return event("s3.amazonaws.com", "PutBucketPolicy", bucketName=bucket)


def group(ec2, project="lake"):
    vpc = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    return ec2.create_security_group(
        GroupName=f"g-{project}",
        Description="test",
        VpcId=vpc,
        TagSpecifications=[
            {"ResourceType": "security-group", "Tags": [{"Key": "Project", "Value": project}]}
        ],
    )["GroupId"]


def allow(ec2, gid, port, cidr):
    ec2.authorize_security_group_ingress(
        GroupId=gid, IpProtocol="tcp", FromPort=port, ToPort=port, CidrIp=cidr
    )


def ingress(ec2, gid):
    perms = ec2.describe_security_groups(GroupIds=[gid])["SecurityGroups"][0]["IpPermissions"]
    return {(p["FromPort"], r["CidrIp"]) for p in perms for r in p["IpRanges"]}


def test_bucket_is_fully_repaired_then_quiet(aws):
    s3, _ = aws
    first = h.handler(s3_event())
    assert {r["rule"] for r in first["results"]} == {
        "s3-public-access",
        "s3-encryption",
        "s3-versioning",
        "s3-tls-only",
    }
    assert all(r["status"] == "fixed" for r in first["results"])
    assert first["actor"].endswith("user/sam")
    # The fix triggers its own event. It must find nothing, or it would loop forever.
    assert h.handler(s3_event())["results"] == []


def test_other_policy_statements_survive(aws):
    s3, _ = aws
    mine = {
        "Sid": "Team",
        "Effect": "Allow",
        "Principal": {"AWS": "arn:aws:iam::123456789012:root"},
        "Action": "s3:GetObject",
        "Resource": f"arn:aws:s3:::{BUCKET}/*",
    }
    # Same Sid as the real rule, but weakened.
    weakened = {**tls_statement(BUCKET), "Effect": "Allow"}
    policy = {"Version": "2012-10-17", "Statement": [mine, weakened]}
    s3.put_bucket_policy(Bucket=BUCKET, Policy=json.dumps(policy))
    h.handler(s3_event())
    after = json.loads(s3.get_bucket_policy(Bucket=BUCKET)["Policy"])["Statement"]
    assert after == [mine, tls_statement(BUCKET)]


def test_unmanaged_bucket_is_left_alone(aws):
    assert h.handler(s3_event("someone-elses"))["results"] == []


def test_only_the_dangerous_firewall_rule_is_removed(aws):
    _, ec2 = aws
    gid = group(ec2)
    allow(ec2, gid, 22, "0.0.0.0/0")
    allow(ec2, gid, 22, "10.0.0.0/16")
    allow(ec2, gid, 443, "0.0.0.0/0")
    h.handler(event("ec2.amazonaws.com", "AuthorizeSecurityGroupIngress", groupId=gid))
    assert ingress(ec2, gid) == {(22, "10.0.0.0/16"), (443, "0.0.0.0/0")}


def test_other_teams_firewall_is_left_alone(aws):
    _, ec2 = aws
    gid = group(ec2, project="payroll")
    allow(ec2, gid, 22, "0.0.0.0/0")
    h.handler(event("ec2.amazonaws.com", "AuthorizeSecurityGroupIngress", groupId=gid))
    assert ingress(ec2, gid) == {(22, "0.0.0.0/0")}


def test_modify_event_shape(aws):
    _, ec2 = aws
    gid = group(ec2)
    allow(ec2, gid, 3389, "0.0.0.0/0")
    request = {"GroupId": gid}
    h.handler(
        event(
            "ec2.amazonaws.com",
            "ModifySecurityGroupRules",
            ModifySecurityGroupRulesRequest=request,
        )
    )
    assert ingress(ec2, gid) == set()


def test_sweep_covers_buckets_and_groups(aws):
    _, ec2 = aws
    gid = group(ec2)
    allow(ec2, gid, 5432, "0.0.0.0/0")
    result = h.handler({"source": "aws.events", "detail": {}})
    assert {r["resource"] for r in result["results"]} == {BUCKET, gid}


def test_audit_mode_reports_without_changing(aws, monkeypatch):
    s3, _ = aws
    monkeypatch.setenv("MODE", "audit")
    result = h.handler(s3_event())
    assert {r["status"] for r in result["results"]} == {"reported"}
    assert "Status" not in s3.get_bucket_versioning(Bucket=BUCKET)


def test_one_failed_fix_does_not_stop_the_rest(aws, monkeypatch):
    s3, _ = aws
    real = h.find

    def broken(*args):
        findings = real(*args)
        findings[0].fix = lambda: 1 / 0
        return findings

    monkeypatch.setattr(h, "find", broken)
    with pytest.raises(h.RemediationFailed):
        h.handler(s3_event())
    assert s3.get_bucket_versioning(Bucket=BUCKET)["Status"] == "Enabled"


def test_refused_api_call_is_ignored(aws):
    e = s3_event()
    e["detail"]["errorCode"] = "AccessDenied"
    assert h.handler(e)["results"] == []


@pytest.mark.parametrize(
    "cidr,expected",
    [
        ("0.0.0.0/0", True),
        ("128.0.0.0/1", True),
        ("::/0", True),
        ("10.0.0.0/8", False),
        ("203.0.113.7/32", False),
        ("2001:db8::/32", False),
    ],
)
def test_open_to_internet(cidr, expected):
    assert is_open_to_internet(cidr) is expected


def test_port_ranges():
    assert exposed_admin_ports({"IpProtocol": "-1"}) == ["all ports"]
    assert exposed_admin_ports({"IpProtocol": "tcp", "FromPort": 20, "ToPort": 25}) == ["SSH (22)"]
    assert exposed_admin_ports({"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443}) == []
