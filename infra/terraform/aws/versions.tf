terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # State holds generated secrets (database password, keys): keep it in an encrypted, versioned, private bucket.
  # Fill in per region with `terraform init -backend-config=backend-<region>.hcl` (bucket, key, region,
  # dynamodb_table, kms_key_id, encrypt = true).
  backend "s3" {}
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = "supply-chain-digital-twin"
      Environment = var.environment
      Region      = var.deployment_region
      ManagedBy   = "terraform"
    }
  }
}