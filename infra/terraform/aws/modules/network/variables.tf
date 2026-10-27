variable "name" {
  type = string
}

variable "vpc_cidr" {
  type = string
}

variable "az_count" {
  type = number
}

variable "single_nat_gateway" {
  type = bool
}

variable "log_retention_days" {
  type = number
}

variable "kms_key_arn" {
  description = "Key that encrypts the flow-log group."
  type        = string
}