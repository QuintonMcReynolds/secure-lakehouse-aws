# CloudTrail records API calls; EventBridge can only react to them if a trail exists.
resource "aws_cloudtrail" "this" {
  name                       = local.trail_name
  s3_bucket_name             = aws_s3_bucket.this["audit"].id
  kms_key_id                 = aws_kms_key.lake.arn
  is_multi_region_trail      = true
  enable_log_file_validation = true
  depends_on                 = [aws_s3_bucket_policy.this]
}

resource "aws_cloudwatch_log_group" "guardrails" {
  name              = "/aws/lambda/${var.project}-guardrails"
  retention_in_days = 90
  kms_key_id        = aws_kms_key.lake.arn
}

resource "aws_sqs_queue" "dead_letters" {
  name                      = "${var.project}-guardrails-dead-letters"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_lambda_function" "guardrails" {
  function_name    = "${var.project}-guardrails"
  role             = aws_iam_role.guardrails.arn
  runtime          = "python3.12"
  handler          = "guardrails.handler.handler"
  filename         = "${path.module}/../dist/guardrails.zip"
  source_code_hash = filebase64sha256("${path.module}/../dist/guardrails.zip")
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      MODE            = var.guardrail_mode
      PROJECT         = var.project
      LAKE_BUCKETS    = join(",", values(local.buckets))
      KMS_KEY_ARN     = aws_kms_key.lake.arn
      ALERT_TOPIC_ARN = aws_sns_topic.alerts.arn
    }
  }
  dead_letter_config {
    target_arn = aws_sqs_queue.dead_letters.arn
  }
  depends_on = [aws_cloudwatch_log_group.guardrails, aws_iam_role_policy.guardrails]
}

locals {
  guardrail_rules = {
    bucket-change = {
      schedule = null
      pattern = jsonencode({
        source        = ["aws.s3"]
        "detail-type" = ["AWS API Call via CloudTrail"]
        detail = {
          eventSource = ["s3.amazonaws.com"]
          eventName = [
            "PutBucketPublicAccessBlock", "DeleteBucketPublicAccessBlock",
            "PutBucketPolicy", "DeleteBucketPolicy", "PutBucketVersioning",
            "PutBucketEncryption", "DeleteBucketEncryption",
          ]
          requestParameters = { bucketName = values(local.buckets) }
        }
      })
    }
    firewall-change = {
      schedule = null
      pattern = jsonencode({
        source        = ["aws.ec2"]
        "detail-type" = ["AWS API Call via CloudTrail"]
        detail = {
          eventSource = ["ec2.amazonaws.com"]
          eventName   = ["AuthorizeSecurityGroupIngress", "ModifySecurityGroupRules"]
        }
      })
    }
    daily-sweep = { schedule = "rate(1 day)", pattern = null }
  }
}

resource "aws_cloudwatch_event_rule" "guardrails" {
  for_each            = local.guardrail_rules
  name                = "${var.project}-${each.key}"
  event_pattern       = each.value.pattern
  schedule_expression = each.value.schedule
}

resource "aws_cloudwatch_event_target" "guardrails" {
  for_each = aws_cloudwatch_event_rule.guardrails
  rule     = each.value.name
  arn      = aws_lambda_function.guardrails.arn
}

resource "aws_lambda_permission" "events" {
  for_each      = aws_cloudwatch_event_rule.guardrails
  statement_id  = each.key
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.guardrails.function_name
  principal     = "events.amazonaws.com"
  source_arn    = each.value.arn
}
