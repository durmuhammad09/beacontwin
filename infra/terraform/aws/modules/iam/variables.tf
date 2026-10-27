variable "name" {
  type = string
}

variable "secret_arns" {
  type = list(string)
}

variable "kms_key_arn" {
  type = string
}

variable "backup_bucket_arn" {
  type = string
}