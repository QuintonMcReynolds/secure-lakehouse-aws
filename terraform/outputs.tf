output "buckets" {
  value = local.buckets
}
output "kms_key_arn" {
  value = aws_kms_key.lake.arn
}
output "alert_topic_arn" {
  value = aws_sns_topic.alerts.arn
}
output "guardrails_function" {
  value = aws_lambda_function.guardrails.function_name
}
output "glue_job" {
  value = aws_glue_job.pipeline.name
}
