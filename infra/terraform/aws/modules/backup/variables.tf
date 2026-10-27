variable "name" {
  type = string
}

variable "bucket_name" {
  description = "Globally unique bucket name (the root module also uses it to scope the backup role)."
  type        = string
}

variable "kms_key_arn" {
  type = string
}

variable "backup_retention_days" {
  type = number
}

variable "schedule" {
  type = string
}

variable "container_image" {
  type = string
}

variable "cluster_arn" {
  type = string
}

variable "execution_role_arn" {
  type = string
}

variable "backup_role_arn" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "app_security_group_id" {
  type = string
}

variable "secret_arns" {
  type = map(string)
}

variable "environment_variables" {
  type = map(string)
}

variable "log_group_name" {
  type = string
}