# One stack = one data region (docs/deployment.md): its own VPC, database, Redis, secrets, keys, backups and logs.
# Apply it once per region with its own state and tfvars; nothing is shared or replicated across regions.
#
# NOTE: written without access to a Terraform binary: run `terraform init -backend=false && terraform validate`
# and `terraform fmt -check -recursive` before the first plan.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  name        = "${var.name}-${var.deployment_region}"
  bucket_name = "${local.name}-${var.environment}-backups-${data.aws_caller_identity.current.account_id}"

  # Plain (non-secret) settings of the application; secrets come from Secrets Manager (modules/secrets).
  environment_variables = merge({
    APP_ENV               = "production"
    LOG_FORMAT            = "json"
    LOG_LEVEL             = "INFO"
    DEPLOYMENT_REGION     = var.deployment_region
    TRUST_PROXY_HEADERS   = "true"
    ENABLE_HSTS           = "true"
    ALLOW_REGISTRATION    = tostring(var.allow_registration)
    BACKUP_RETENTION_DAYS = tostring(var.backup_retention_days)
    HEALTH_REQUIRE_WORKER = "false"
    METRICS_ENABLED       = "false"
  }, var.domain_name != "" ? { SSO_SP_BASE_URL = "https://${var.domain_name}" } : {})
}

# One customer-managed key for databases, caches, secrets, logs and backups of this stack (annual rotation).
data "aws_iam_policy_document" "kms" {
  statement {
    sid       = "AccountAdministration"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }

  statement {
    sid       = "CloudWatchAlarmsToSns"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
  }

  statement {
    sid       = "CloudWatchLogs"
    actions   = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["logs.${data.aws_region.current.name}.amazonaws.com"]
    }

    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:*"]
    }
  }
}

resource "aws_kms_key" "main" {
  description             = "${local.name} data encryption"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.kms.json
}

resource "aws_kms_alias" "main" {
  name          = "alias/${local.name}"
  target_key_id = aws_kms_key.main.key_id
}

module "network" {
  source = "./modules/network"

  name               = local.name
  vpc_cidr           = var.vpc_cidr
  az_count           = var.az_count
  single_nat_gateway = var.single_nat_gateway
  log_retention_days = var.log_retention_days
  kms_key_arn        = aws_kms_key.main.arn
}

# Containers (API, worker, backup task). Created here so the database and Redis can allow exactly this group.
resource "aws_security_group" "app" {
  name        = "${local.name}-app"
  description = "Application containers"
  vpc_id      = module.network.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "app_https" {
  security_group_id = aws_security_group.app.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "HTTPS out: image registry, Secrets Manager, S3, webhooks, ERP APIs, SSO providers"
}

resource "aws_vpc_security_group_egress_rule" "app_smtp" {
  security_group_id = aws_security_group.app.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 587
  to_port           = 587
  description       = "SMTP submission for alert e-mails"
}

resource "aws_vpc_security_group_egress_rule" "app_to_db" {
  security_group_id            = aws_security_group.app.id
  referenced_security_group_id = module.database.security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  description                  = "PostgreSQL"
}

resource "aws_vpc_security_group_egress_rule" "app_to_redis" {
  security_group_id            = aws_security_group.app.id
  referenced_security_group_id = module.redis.security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  description                  = "Redis"
}

module "database" {
  source = "./modules/database"

  name                  = local.name
  vpc_id                = module.network.vpc_id
  private_subnet_ids    = module.network.private_subnet_ids
  app_security_group_id = aws_security_group.app.id
  kms_key_arn           = aws_kms_key.main.arn
  instance_class        = var.db_instance_class
  allocated_storage     = var.db_allocated_storage
  max_allocated_storage = var.db_max_allocated_storage
  multi_az              = var.db_multi_az
  backup_retention_days = var.db_backup_retention_days
  deletion_protection   = var.deletion_protection
}

module "redis" {
  source = "./modules/redis"

  name                  = local.name
  vpc_id                = module.network.vpc_id
  private_subnet_ids    = module.network.private_subnet_ids
  app_security_group_id = aws_security_group.app.id
  kms_key_arn           = aws_kms_key.main.arn
  node_type             = var.redis_node_type
}

module "secrets" {
  source = "./modules/secrets"

  name        = var.name
  environment = "${var.deployment_region}-${var.environment}"
  kms_key_arn = aws_kms_key.main.arn
  db_username = module.database.username
  db_password = module.database.password
  db_host     = module.database.address
  db_port     = module.database.port
  db_name     = module.database.db_name
  redis_uri   = module.redis.uri
}

module "iam" {
  source = "./modules/iam"

  name              = local.name
  secret_arns       = values(module.secrets.arns)
  kms_key_arn       = aws_kms_key.main.arn
  backup_bucket_arn = "arn:aws:s3:::${local.bucket_name}"
}

module "app" {
  source = "./modules/app"

  name                  = local.name
  vpc_id                = module.network.vpc_id
  public_subnet_ids     = module.network.public_subnet_ids
  private_subnet_ids    = module.network.private_subnet_ids
  app_security_group_id = aws_security_group.app.id
  kms_key_arn           = aws_kms_key.main.arn
  container_image       = var.container_image
  api_cpu               = var.api_cpu
  api_memory            = var.api_memory
  api_desired_count     = var.api_desired_count
  worker_cpu            = var.worker_cpu
  worker_memory         = var.worker_memory
  execution_role_arn    = module.iam.execution_role_arn
  api_role_arn          = module.iam.api_role_arn
  worker_role_arn       = module.iam.worker_role_arn
  secret_arns           = module.secrets.arns
  environment_variables = local.environment_variables
  domain_name           = var.domain_name
  route53_zone_id       = var.route53_zone_id
  certificate_arn       = var.certificate_arn
  alb_ingress_cidrs     = var.alb_ingress_cidrs
  log_retention_days    = var.log_retention_days
  deletion_protection   = var.deletion_protection
}

module "backup" {
  source = "./modules/backup"

  name                  = local.name
  bucket_name           = local.bucket_name
  kms_key_arn           = aws_kms_key.main.arn
  backup_retention_days = var.backup_retention_days
  schedule              = var.backup_schedule
  container_image       = var.container_image
  cluster_arn           = module.app.cluster_arn
  execution_role_arn    = module.iam.execution_role_arn
  backup_role_arn       = module.iam.backup_role_arn
  private_subnet_ids    = module.network.private_subnet_ids
  app_security_group_id = aws_security_group.app.id
  secret_arns           = module.secrets.arns
  environment_variables = local.environment_variables
  log_group_name        = module.app.log_group_names["backup"]
}

# ---------------------------------------------------------------- alarms (evidence of monitoring)

resource "aws_sns_topic" "alarms" {
  name              = "${local.name}-alarms"
  kms_master_key_id = aws_kms_key.main.id
}

resource "aws_sns_topic_subscription" "email" {
  count = var.alarm_email != "" ? 1 : 0

  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  alarm_name          = "${local.name}-api-5xx"
  alarm_description   = "The API is returning 5xx responses."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  dimensions = {
    LoadBalancer = module.app.alb_arn_suffix
  }
}

resource "aws_cloudwatch_metric_alarm" "unhealthy_hosts" {
  alarm_name          = "${local.name}-api-unhealthy"
  alarm_description   = "A container failed its liveness check."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "UnHealthyHostCount"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  dimensions = {
    LoadBalancer = module.app.alb_arn_suffix
    TargetGroup  = module.app.target_group_arn_suffix
  }
}

resource "aws_cloudwatch_metric_alarm" "db_cpu" {
  alarm_name          = "${local.name}-db-cpu"
  alarm_description   = "Database CPU above 80% for 15 minutes."
  namespace           = "AWS/RDS"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  dimensions = {
    DBInstanceIdentifier = module.database.identifier
  }
}

resource "aws_cloudwatch_metric_alarm" "db_storage" {
  alarm_name          = "${local.name}-db-free-storage"
  alarm_description   = "Database free storage below 10 GiB."
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10737418240
  comparison_operator = "LessThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  dimensions = {
    DBInstanceIdentifier = module.database.identifier
  }
}

# The backup task writes its logs to /<name>/backup: a failed run logs "ERROR:" (scripts/backup_db.py).
resource "aws_cloudwatch_log_metric_filter" "backup_failed" {
  name           = "${local.name}-backup-failed"
  log_group_name = module.app.log_group_names["backup"]
  pattern        = "ERROR"

  metric_transformation {
    name      = "BackupErrors"
    namespace = "SCDT/${local.name}"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "backup_failed" {
  alarm_name          = "${local.name}-backup-failed"
  alarm_description   = "The daily backup logged an error."
  namespace           = "SCDT/${local.name}"
  metric_name         = "BackupErrors"
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}