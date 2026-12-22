resource "aws_s3_object" "code" {
  for_each = {
    "lakehouse.zip" = "${path.module}/../dist/lakehouse.zip"
    "glue_entry.py" = "${path.module}/../jobs/glue_entry.py"
  }
  bucket      = aws_s3_bucket.this["artifacts"].id
  key         = each.key
  source      = each.value
  source_hash = filemd5(each.value)
  depends_on  = [aws_s3_bucket_server_side_encryption_configuration.this]
}

resource "aws_glue_catalog_database" "gold" {
  name = "${replace(var.project, "-", "_")}_gold"
}

resource "aws_cloudwatch_log_group" "glue" {
  name              = "/${var.project}/glue"
  retention_in_days = 90
  kms_key_id        = aws_kms_key.lake.arn
}

resource "aws_glue_security_configuration" "lake" {
  name = var.project
  encryption_configuration {
    cloudwatch_encryption {
      cloudwatch_encryption_mode = "SSE-KMS"
      kms_key_arn                = aws_kms_key.lake.arn
    }
    job_bookmarks_encryption {
      job_bookmarks_encryption_mode = "CSE-KMS"
      kms_key_arn                   = aws_kms_key.lake.arn
    }
    s3_encryption {
      s3_encryption_mode = "SSE-KMS"
      kms_key_arn        = aws_kms_key.lake.arn
    }
  }
}

resource "aws_glue_job" "pipeline" {
  name                   = "${var.project}-pipeline"
  role_arn               = aws_iam_role.pipeline.arn
  glue_version           = "5.0"
  worker_type            = "G.1X"
  number_of_workers      = 2
  timeout                = 30
  max_retries            = 1
  security_configuration = aws_glue_security_configuration.lake.name

  command {
    script_location = "s3://${aws_s3_bucket.this["artifacts"].id}/glue_entry.py"
    python_version  = "3"
  }
  # Tables assume a single writer.
  execution_property {
    max_concurrent_runs = 1
  }
  default_arguments = {
    "--extra-py-files"                   = "s3://${aws_s3_bucket.this["artifacts"].id}/lakehouse.zip"
    "--lake_root"                        = "s3://${aws_s3_bucket.this["lake"].id}"
    "--catalog_db"                       = aws_glue_catalog_database.gold.name
    "--metrics_namespace"                = var.project
    "--enable-glue-datacatalog"          = "true"
    "--enable-continuous-cloudwatch-log" = "true"
    "--continuous-log-logGroup"          = aws_cloudwatch_log_group.glue.name
    "--enable-metrics"                   = "true"
    "--TempDir"                          = "s3://${aws_s3_bucket.this["artifacts"].id}/tmp/"
  }
}

resource "aws_glue_trigger" "nightly" {
  name              = "${var.project}-nightly"
  type              = "SCHEDULED"
  schedule          = "cron(0 6 * * ? *)"
  start_on_creation = var.schedule_enabled
  enabled           = var.schedule_enabled
  actions {
    job_name = aws_glue_job.pipeline.name
  }
}
