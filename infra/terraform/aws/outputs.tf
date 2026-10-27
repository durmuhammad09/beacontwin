output "load_balancer_dns_name" {
  description = "Point the public DNS name at this (done automatically with route53_zone_id)."
  value       = module.app.alb_dns_name
}

output "backup_bucket" {
  value = module.backup.bucket_name
}

output "alarm_topic_arn" {
  value = aws_sns_topic.alarms.arn
}

output "secret_names" {
  description = "Secrets Manager secrets holding the application's keys (values are never output)."
  value       = keys(module.secrets.arns)
}