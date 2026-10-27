# Application secrets in AWS Secrets Manager (encrypted with the stack's KMS key). Values are generated here, so
# nobody types or sees them; containers receive them as environment variables at start-up (ECS "secrets").
# Rotation of the JWT secret / pepper / encryption keys is a manual, documented procedure (docs/security/access-control.md):
# changing a value in Secrets Manager and redeploying applies it.

resource "random_password" "jwt" {
  length  = 64
  special = false
}

resource "random_password" "pepper" {
  length  = 48
  special = false
}

# Fernet keys are 32 random bytes, URL-safe base64 with padding (44 characters).
resource "random_id" "fernet" {
  for_each = toset(["sso", "integrations", "backup"])

  byte_length = 32
}

locals {
  database_url = "postgresql://${var.db_username}:${var.db_password}@${var.db_host}:${var.db_port}/${var.db_name}?sslmode=require"

  values = {
    DATABASE_URL                = local.database_url
    RATE_LIMIT_STORAGE_URI      = var.redis_uri
    JWT_SECRET_KEY              = random_password.jwt.result
    API_KEY_PEPPER              = random_password.pepper.result
    SSO_ENCRYPTION_KEY          = "${random_id.fernet["sso"].b64_url}="
    INTEGRATIONS_ENCRYPTION_KEY = "${random_id.fernet["integrations"].b64_url}="
    BACKUP_ENCRYPTION_KEY       = "${random_id.fernet["backup"].b64_url}="
  }
}

resource "aws_secretsmanager_secret" "this" {
  for_each = nonsensitive(toset(keys(local.values)))

  name                    = "${var.name}/${var.environment}/${each.key}"
  kms_key_id              = var.kms_key_arn
  recovery_window_in_days = 30
}

resource "aws_secretsmanager_secret_version" "this" {
  for_each = nonsensitive(toset(keys(local.values)))

  secret_id     = aws_secretsmanager_secret.this[each.key].id
  secret_string = local.values[each.key]
}