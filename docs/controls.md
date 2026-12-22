# Security control mapping

How this project supports selected NIST SP 800-53 Rev. 5 controls, the catalogue behind RMF and
FedRAMP. This is a design aid. It is not an assessment, and it does not make a system compliant.

| Control | What the project does | Evidence |
|---|---|---|
| AC-3 Access enforcement | Analysts can read gold only | `terraform/iam.tf`, policy `analyst` |
| AC-6 Least privilege | Separate pipeline, analyst and guardrail permissions; audit mode can't write | `terraform/iam.tf` |
| AU-2, AU-12 Event logging | Multi-region CloudTrail | `terraform/guardrails.tf` |
| AU-9 Protection of audit information | Encrypted, versioned audit bucket with log file validation | `terraform/guardrails.tf`, `storage.tf` |
| CM-2 Baseline configuration | All infrastructure is in Terraform | `terraform/` |
| CM-6 Configuration settings | Live settings are compared with the baseline and restored | `src/guardrails/rules.py` |
| SC-7 Boundary protection | Public access blocked; admin ports closed to the internet | `src/guardrails/rules.py` |
| SC-8 Transmission confidentiality | Buckets refuse unencrypted connections | `terraform/storage.tf` |
| SC-12, SC-28 Keys and data at rest | Customer-managed KMS key with rotation | `terraform/storage.tf` |
| SI-4 System monitoring | Alerts for findings, failed jobs and bad data | `terraform/monitoring.tf` |
| SI-10 Input validation | Data contracts and quarantine | `src/lakehouse/contracts.py` |

Not covered: identity provider and MFA, network isolation for Glue, vulnerability scanning,
backup to a second region, and FIPS endpoints.
