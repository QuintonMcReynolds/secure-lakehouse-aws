locals {
  lake_arn      = aws_s3_bucket.this["lake"].arn
  artifacts_arn = aws_s3_bucket.this["artifacts"].arn
  gold_catalog = [
    "arn:aws:glue:${var.region}:${local.account}:catalog",
    "arn:aws:glue:${var.region}:${local.account}:database/${aws_glue_catalog_database.gold.name}",
    "arn:aws:glue:${var.region}:${local.account}:table/${aws_glue_catalog_database.gold.name}/*",
  ]
}

data "aws_iam_policy_document" "assume" {
  for_each = toset(["glue", "lambda"])
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["${each.key}.amazonaws.com"]
    }
  }
}

# --- Pipeline: reads and writes the lake, reads its own code -------------------------------
resource "aws_iam_role" "pipeline" {
  name               = "${var.project}-pipeline"
  assume_role_policy = data.aws_iam_policy_document.assume["glue"].json
}

data "aws_iam_policy_document" "pipeline" {
  statement {
    actions   = ["s3:ListBucket"]
    resources = [local.lake_arn, local.artifacts_arn]
  }
  statement {
    sid       = "ReadLandingAndCode"
    actions   = ["s3:GetObject"]
    resources = ["${local.lake_arn}/landing/*", "${local.artifacts_arn}/*"]
  }
  statement {
    sid     = "WriteLayers"
    actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = concat(
      [for p in ["bronze", "silver", "gold", "quarantine", "_batches"] : "${local.lake_arn}/${p}/*"],
      # Marker objects Glue's S3 driver writes beside a new top-level folder.
      [for p in ["bronze", "silver", "gold", "quarantine", "_batches"] : "${local.lake_arn}/${p}_$folder$"],
      ["${local.artifacts_arn}/tmp/*"],
    )
  }
  statement {
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"]
    resources = [aws_kms_key.lake.arn]
  }
  statement {
    sid = "PublishGoldTables"
    actions = [
      "glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables",
      "glue:GetPartitions", "glue:CreateTable", "glue:UpdateTable",
    ]
    # Spark also looks up the "default" database when it starts.
    resources = concat(local.gold_catalog, [
      "arn:aws:glue:${var.region}:${local.account}:database/default",
      "arn:aws:glue:${var.region}:${local.account}:database/global_temp",
    ])
  }
  statement {
    actions   = ["glue:GetSecurityConfiguration", "logs:AssociateKmsKey"]
    resources = ["*"]
  }
  statement {
    actions = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [
      "arn:aws:logs:${var.region}:${local.account}:log-group:/${var.project}/*",
      "arn:aws:logs:${var.region}:${local.account}:log-group:/aws-glue/*",
    ]
  }
  statement {
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"] # this action has no resource-level control, so limit it by namespace
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [var.project, "Glue"]
    }
  }
}

resource "aws_iam_role_policy" "pipeline" {
  role   = aws_iam_role.pipeline.id
  policy = data.aws_iam_policy_document.pipeline.json
}

# --- Analysts: gold only. No landing, bronze, silver or quarantine. ------------------------
data "aws_iam_policy_document" "analyst" {
  statement {
    actions   = ["s3:ListBucket"]
    resources = [local.lake_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["gold/*"]
    }
  }
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${local.lake_arn}/gold/*"]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.lake.arn]
  }
  statement {
    actions   = ["glue:GetDatabase", "glue:GetTable", "glue:GetTables", "glue:GetPartitions"]
    resources = local.gold_catalog
  }
}

resource "aws_iam_policy" "analyst" {
  name        = "${var.project}-analyst"
  description = "Read-only access to gold tables. Attach to the analyst role or permission set."
  policy      = data.aws_iam_policy_document.analyst.json
}

# --- Guardrails: may only tighten settings, and only on this project's resources -----------
resource "aws_iam_role" "guardrails" {
  name               = "${var.project}-guardrails"
  assume_role_policy = data.aws_iam_policy_document.assume["lambda"].json
}

data "aws_iam_policy_document" "guardrails" {
  statement {
    sid = "ReadBuckets"
    actions = [
      "s3:GetBucketPublicAccessBlock", "s3:GetEncryptionConfiguration",
      "s3:GetBucketVersioning", "s3:GetBucketPolicy",
    ]
    resources = [for b in aws_s3_bucket.this : b.arn]
  }
  statement {
    sid       = "ReadFirewalls"
    actions   = ["ec2:DescribeSecurityGroups", "ec2:DescribeSecurityGroupRules"]
    resources = ["*"]
  }
  # In audit mode the function has no permission to change anything.
  dynamic "statement" {
    for_each = var.guardrail_mode == "enforce" ? [1] : []
    content {
      sid = "FixBuckets"
      actions = [
        "s3:PutBucketPublicAccessBlock", "s3:PutEncryptionConfiguration",
        "s3:PutBucketVersioning", "s3:PutBucketPolicy",
      ]
      resources = [for b in aws_s3_bucket.this : b.arn]
    }
  }
  dynamic "statement" {
    for_each = var.guardrail_mode == "enforce" ? [1] : []
    content {
      sid       = "FixFirewalls"
      actions   = ["ec2:RevokeSecurityGroupIngress"]
      resources = ["arn:aws:ec2:${var.region}:${local.account}:security-group/*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/Project"
        values   = [var.project]
      }
    }
  }
  statement {
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.dead_letters.arn]
  }
  statement {
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = [aws_kms_key.lake.arn]
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.guardrails.arn}:*"]
  }
}

resource "aws_iam_role_policy" "guardrails" {
  role   = aws_iam_role.guardrails.id
  policy = data.aws_iam_policy_document.guardrails.json
}
