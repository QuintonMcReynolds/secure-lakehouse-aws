# Azure equivalents

The PySpark code is not tied to AWS. This is how the platform pieces would map; none of it is
built here.

| Here | Azure |
|---|---|
| S3 | Azure Data Lake Storage Gen2 |
| Glue job | Azure Databricks, or Synapse Spark pool |
| Glue trigger | Azure Data Factory trigger |
| Glue Data Catalog | Unity Catalog |
| KMS | Key Vault |
| IAM roles | Managed identities with Azure RBAC |
| CloudTrail and EventBridge | Activity Log and Event Grid |
| Lambda guardrails | Azure Functions, with Azure Policy for prevention |
| CloudWatch and SNS | Azure Monitor and action groups |

What would change in code: `metrics.py` (CloudWatch client), `jobs/glue_entry.py`, and all of
`src/guardrails`, which calls AWS APIs directly.
