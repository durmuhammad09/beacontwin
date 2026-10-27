variable "name" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "public_subnet_ids" {
  type = list(string)
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "app_security_group_id" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "container_image" {
  type = string
}

variable "api_cpu" {
  type = number
}

variable "api_memory" {
  type = number
}

variable "api_desired_count" {
  type = number
}

variable "worker_cpu" {
  type = number
}

variable "worker_memory" {
  type = number
}

variable "execution_role_arn" {
  type = string
}

variable "api_role_arn" {
  type = string
}

variable "worker_role_arn" {
  type = string
}

variable "secret_arns" {
  description = "Environment variable name to Secrets Manager ARN."
  type        = map(string)
}

variable "environment_variables" {
  description = "Plain (non-secret) environment variables."
  type        = map(string)
}

variable "domain_name" {
  type = string
}

variable "route53_zone_id" {
  type = string
}

variable "certificate_arn" {
  type = string
}

variable "alb_ingress_cidrs" {
  type = list(string)
}

variable "log_retention_days" {
  type = number
}

variable "deletion_protection" {
  type = bool
}