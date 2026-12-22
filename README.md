# Secure lakehouse on AWS

A PySpark data pipeline on AWS that also protects itself. It turns raw files, API responses and
database change feeds into analytics tables. If someone makes the data lake public, turns off
encryption or opens an admin port to the internet, a Lambda function reports it and can undo it.

The example data is synthetic: equipment, spare parts and maintenance work orders for four
invented units.

```mermaid
flowchart LR
  subgraph Pipeline [Glue job, PySpark]
    L[landing<br/>CSV, JSON, CDC] --> B[bronze<br/>as received]
    B --> V{contract<br/>checks}
    V -->|pass| S[silver<br/>merged, typed]
    V -->|fail| Q[quarantine<br/>with reasons]
    S --> G[gold<br/>Spark SQL]
  end
  G --> A[Analysts<br/>gold only]
  T[CloudTrail] --> E[EventBridge] --> F[Lambda guardrails]
  F -->|repair| Pipeline
  F -->|alert| N[SNS]
```

## Run it

Needs Python 3.10+, Java 17 and Terraform (or OpenTofu). No AWS account.

Java 24 and newer don't work with Spark 3.5. If `java -version` shows one, install 17 beside it:

```bash
brew install openjdk@17   # macOS
export JAVA_HOME="$(brew --prefix openjdk@17)/libexec/openjdk.jdk/Contents/Home"
```

Then:

```bash
python3 -m venv .venv && source .venv/bin/activate
make setup
make run          # process three days of data and print the gold tables
make test
make local-cloud  # deploy the Terraform to a simulated AWS, attack it, check the repairs
```

On a Mac, if this folder is synced by iCloud (Documents and Desktop often are), create the
environment elsewhere, for example `python3 -m venv ~/.venvs/secure-lakehouse`. iCloud can move
its files off the disk, which makes Python very slow or stops it starting.

`make local-cloud` ends like this:

```
Fresh deployment: compliant, 0 findings

Attack: lake made public, TLS policy deleted, versioning off, SSH open to the world

  fixed    s3-public-access     Block Public Access is not fully on
  fixed    s3-versioning        versioning is Suspended
  fixed    s3-tls-only          bucket policy does not require encrypted connections
  fixed    sg-open-admin-port   SSH (22) open to 0.0.0.0/0

Sweep after repair: compliant, 0 findings
```

## What it demonstrates

| Skill | Where |
|---|---|
| Full, incremental and CDC loads (insert, update, delete) | `src/lakehouse/pipeline.py`, `merge.py` |
| Schema validation and quarantine | `src/lakehouse/contracts.py` |
| Safe reruns, rollback and crash safety | `src/lakehouse/tables.py` |
| Spark SQL analytics | `src/lakehouse/gold.py` |
| Automatic security remediation | `src/guardrails/` |
| Terraform: Glue, S3, KMS, IAM, Lambda, EventBridge, CloudTrail | `terraform/` |
| Role-based access: analysts can read gold and nothing else | `terraform/iam.tf` |
| Monitoring and alerts | `terraform/monitoring.tf`, `docs/runbook.md` |
| CI | `.github/workflows/ci.yml` |

## Design choices

- **Events can arrive late, twice or out of order.** The merge keeps the highest sequence number
  per key, so arrival order doesn't matter. Deleted rows stay as markers, so a late update can't
  bring one back. A test replays the feed in plain Python and compares the result with Spark's.
- **Bad data stops before it spreads.** Bad rows are quarantined with a reason. If more than 25%
  of a source is bad, or a full extract is empty, the batch is refused and the table is untouched.
- **Guardrails read the live state, not the event.** A repair triggers its own event; the second
  check finds nothing wrong, so there is no loop.
- **Guardrails start in `audit` mode,** where the role has no permission to change anything. They
  only touch this project's buckets and security groups tagged with its name.
- **Versioned Parquet instead of Delta Lake or Iceberg.** It keeps the commit logic small and easy
  to read. The cost: only one job may write at a time. With several writers, use Delta or Iceberg.

## Limits

- **It has not been deployed to a real AWS account.** The Terraform was applied to moto, an AWS
  simulator, which does not enforce IAM, deliver EventBridge events or run Glue. Expect to check
  those three on a first real deployment.
- Repairs are not instant. CloudTrail events usually take minutes to arrive.
- A quarantined update leaves the previous version of that row in silver until it is fixed.

## Deploying to AWS

This creates billable resources: a KMS key, CloudTrail storage, and Glue for each run.

```bash
python3 scripts/build.py
cd terraform
terraform init
terraform apply -var alert_email=you@example.com   # guardrails only report
terraform apply -var alert_email=you@example.com -var guardrail_mode=enforce
```

More: [security control mapping](docs/controls.md), [runbook](docs/runbook.md),
[Azure equivalents](docs/azure.md).
