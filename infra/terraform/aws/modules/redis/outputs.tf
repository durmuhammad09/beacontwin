output "uri" {
  description = "rediss:// URI with the AUTH token, for RATE_LIMIT_STORAGE_URI."
  value       = "rediss://:${random_password.auth.result}@${aws_elasticache_replication_group.this.primary_endpoint_address}:6379"
  sensitive   = true
}
output "security_group_id" {
  value = aws_security_group.redis.id
}
