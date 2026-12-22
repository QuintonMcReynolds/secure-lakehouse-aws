"""Deploys the Terraform to a simulated AWS on this machine, attacks it, and checks the repairs.

Uses moto as the simulator: no AWS account, no cost. moto does not run Lambda or deliver events
here, so this script calls the handler directly with the deployed function's own settings.
It proves the logic and the wiring of settings; it does not prove IAM permissions, which moto
does not enforce.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENDPOINT = "http://127.0.0.1:5555"
OVERRIDE = """
provider "aws" {
  s3_use_path_style           = true
  skip_credentials_validation = true
  skip_metadata_api_check     = true
}
"""
sys.path.insert(0, str(ROOT / "src"))
os.environ.update(
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ENDPOINT_URL=ENDPOINT,
)
os.environ.pop("AWS_PROFILE", None)
os.environ.pop("AWS_SESSION_TOKEN", None)


def wait_for_server(server: subprocess.Popen, log: Path, seconds: int = 180) -> None:
    """The first start can be slow: Python compiles moto and macOS scans the new files."""
    print("Starting the simulated AWS (the first time can take a few minutes)", flush=True)
    # Skip any system proxy, which could swallow requests to this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    problem = "no response"
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if server.poll() is not None:
            problem = "it stopped. Run `make setup`, and check nothing else uses port 5555"
            break
        try:
            opener.open(f"{ENDPOINT}/moto-api/", timeout=5).close()
            return
        except OSError as err:
            problem = str(err)
            time.sleep(0.5)
    sys.exit(f"The simulated AWS did not start: {problem}\n{log.read_text()[-3000:]}")


def deploy(work: Path) -> dict:
    """Apply a copy of the Terraform, so nothing local-only can leak into the real config."""
    terraform = shutil.which("terraform") or shutil.which("tofu")
    if not terraform:
        sys.exit("Install Terraform (or OpenTofu) first.")
    for folder in ("terraform", "dist", "jobs"):
        ignore = shutil.ignore_patterns(".terraform*", "*.tfstate*", "*.tfvars")
        shutil.copytree(ROOT / folder, work / folder, ignore=ignore)
    (work / "terraform" / "local_override.tf").write_text(OVERRIDE)

    def run(*args: str) -> str:
        cmd = [terraform, f"-chdir={work / 'terraform'}", *args]
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode:
            sys.exit(done.stdout[-3000:] + done.stderr[-5000:])
        return done.stdout

    run("init", "-input=false", "-no-color")
    apply = ["apply", "-auto-approve", "-input=false", "-no-color", "-var=guardrail_mode=enforce"]
    # moto ignores policy conditions, so once the TLS-only policy exists it refuses every object
    # request, encrypted or not. Upload the code first, then create the rest without re-reading it.
    run(*apply, "-target=aws_s3_object.code")
    applied = run(*apply, "-refresh=false")
    print(next(line for line in applied.splitlines() if line.startswith("Apply complete")))
    return {k: v["value"] for k, v in json.loads(run("output", "-json")).items()}


def attack_and_verify(out: dict) -> None:
    import boto3

    from guardrails.handler import handler

    s3, ec2 = boto3.client("s3"), boto3.client("ec2")
    settings = boto3.client("lambda").get_function_configuration(
        FunctionName=out["guardrails_function"]
    )["Environment"]["Variables"]
    os.environ.update(settings)
    lake = out["buckets"]["lake"]

    clean = handler({"detail": {}})["results"]
    assert clean == [], f"fresh deployment should already be compliant: {clean}"
    print("Fresh deployment: compliant, 0 findings\n")

    s3.delete_public_access_block(Bucket=lake)
    s3.delete_bucket_policy(Bucket=lake)
    s3.put_bucket_versioning(Bucket=lake, VersioningConfiguration={"Status": "Suspended"})
    vpc = ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
    tags = [{"Key": "Project", "Value": settings["PROJECT"]}]
    group = ec2.create_security_group(
        GroupName="oops",
        Description="attack",
        VpcId=vpc,
        TagSpecifications=[{"ResourceType": "security-group", "Tags": tags}],
    )["GroupId"]
    ec2.authorize_security_group_ingress(
        GroupId=group, IpProtocol="tcp", FromPort=22, ToPort=22, CidrIp="0.0.0.0/0"
    )

    def event(source: str, name: str, **params) -> dict:
        who = {"arn": "arn:aws:iam::123456789012:user/careless"}
        detail = {"eventSource": source, "eventName": name, "requestParameters": params}
        return {"detail": detail | {"userIdentity": who}}

    print("Attack: lake made public, TLS policy deleted, versioning off, SSH open to the world")
    fixed = handler(event("s3.amazonaws.com", "DeleteBucketPolicy", bucketName=lake))["results"]
    fixed += handler(event("ec2.amazonaws.com", "AuthorizeSecurityGroupIngress", groupId=group))[
        "results"
    ]
    print()
    for r in fixed:
        print(f"  {r['status']:<8} {r['rule']:<20} {r['detail']}")

    assert {r["rule"] for r in fixed} == {
        "s3-public-access",
        "s3-tls-only",
        "s3-versioning",
        "sg-open-admin-port",
    }
    assert all(r["status"] == "fixed" for r in fixed)
    assert handler({"detail": {}})["results"] == []
    print("\nSweep after repair: compliant, 0 findings")


def main() -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build.py")], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "moto.log"
        with log.open("w") as out:
            server = subprocess.Popen(
                [sys.executable, "-m", "moto.server", "-H", "127.0.0.1", "-p", "5555"],
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        try:
            wait_for_server(server, log)
            print("Building the cloud with Terraform (downloads the AWS plugin)", flush=True)
            attack_and_verify(deploy(Path(tmp) / "work"))
        finally:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    main()
