variable "region" {
  description = "AWS region of this stack (eu-west-1, us-east-1, ca-central-1 ...). One stack per data region."
  type        = string
}

variable "deployment_region" {
  description = "Value of DEPLOYMENT_REGION for the application (eu, na, uk, ca ...). See docs/deployment.md."
  type        = string
}

variable "environment" {
  description = "Environment name used in resource names and tags."
  type        = string
  default     = "production"
}

variable "name" {
  description = "Name prefix for all resources."
  type        = string
  default     = "scdt"
}

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "az_count" {
  description = "Number of availability zones (2 or 3)."
  type        = number
  default     = 2
}

variable "single_nat_gateway" {
  description = "One NAT gateway for all zones (cheaper, less resilient) instead of one per zone."
  type        = bool
  default     = false
}

variable "container_image" {
  description = "Image of the application (API and worker), e.g. <account>.dkr.ecr.<region>.amazonaws.com/scdt:3.3.0. Pin a tag or digest."
  type        = string
}

variable "api_cpu" {
  type    = number
  default = 1024
}

variable "api_memory" {
  type    = number
  default = 2048
}

variable "api_desired_count" {
  type    = number
  default = 2
}

variable "worker_cpu" {
  type    = number
  default = 512
}

variable "worker_memory" {
  type    = number
  default = 1024
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.medium"
}

variable "db_allocated_storage" {
  description = "GiB; storage autoscaling grows it up to db_max_allocated_storage."
  type        = number
  default     = 50
}

variable "db_max_allocated_storage" {
  type    = number
  default = 500
}

variable "db_multi_az" {
  type    = bool
  default = true
}

variable "db_backup_retention_days" {
  description = "Managed point-in-time-recovery window in days (1-35)."
  type        = number
  default     = 14
}

variable "redis_node_type" {
  type    = string
  default = "cache.t4g.small"
}

variable "domain_name" {
  description = "Public host name of the API in this region (e.g. na.app.example.com). Empty: only the load balancer's own DNS name."
  type        = string
  default     = ""
}

variable "route53_zone_id" {
  description = "Hosted zone of domain_name. With it, the ACM certificate is requested, DNS-validated and the record is created."
  type        = string
  default     = ""
}

variable "certificate_arn" {
  description = "Existing ACM certificate in this region, used when route53_zone_id is empty. One of the two is required."
  type        = string
  default     = ""
}

variable "alb_ingress_cidrs" {
  description = "Who may reach the load balancer on 443."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "allow_registration" {
  description = "ALLOW_REGISTRATION: whether anyone can create a company."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "CloudWatch retention of application logs (days; a CloudWatch-supported value)."
  type        = number
  default     = 365
}

variable "backup_retention_days" {
  description = "How long encrypted logical backups stay in S3 (BACKUP_RETENTION_DAYS)."
  type        = number
  default     = 35
}

variable "backup_schedule" {
  description = "EventBridge Scheduler expression for the daily backup (UTC)."
  type        = string
  default     = "cron(15 1 * * ? *)"
}

variable "alarm_email" {
  description = "E-mail subscribed to the alarm topic (must confirm the subscription). Empty: topic only."
  type        = string
  default     = ""
}

variable "deletion_protection" {
  description = "Protect the database and the load balancer from deletion. Turn off only to tear down a test stack."
  type        = bool
  default     = true
}