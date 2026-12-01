terraform {
  required_version = ">= 1.8"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # tofu init -backend-config=backend.hcl (copy backend.hcl.example; see docs/hosting.md)
  backend "s3" {}
}

provider "aws" {
  region  = var.region
  profile = var.aws_profile

  default_tags {
    tags = {
      project = var.project
      stage   = var.stage
    }
  }
}

locals {
  name       = "${var.project}-${var.stage}"
  ssm_prefix = "/${var.project}/${var.stage}"
}

module "dns" {
  source = "./modules/dns"

  domain_name = var.domain_name
  ssm_prefix  = local.ssm_prefix
}

module "auth" {
  source = "./modules/auth"

  name                = local.name
  ssm_prefix          = local.ssm_prefix
  site_url            = "https://${var.domain_name}"
  admin_email         = var.admin_email
  refresh_token_days  = var.refresh_token_days
  deletion_protection = var.deletion_protection
}

module "data" {
  source = "./modules/data"

  name                = local.name
  ssm_prefix          = local.ssm_prefix
  deletion_protection = var.deletion_protection
}

module "storage" {
  source = "./modules/storage"

  name                  = local.name
  ssm_prefix            = local.ssm_prefix
  upload_retention_days = var.upload_retention_days
}

module "secrets" {
  source = "./modules/secrets"

  project    = var.project
  stage      = var.stage
  ssm_prefix = local.ssm_prefix
}
