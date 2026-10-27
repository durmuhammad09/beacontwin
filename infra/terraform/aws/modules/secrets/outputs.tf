output "arns" {
  description = "Secret name (the environment variable it feeds) to ARN."
  value       = { for key, secret in aws_secretsmanager_secret.this : key => secret.arn }
}