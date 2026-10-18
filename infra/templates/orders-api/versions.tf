terraform {
  required_version = "~> 1.16"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.69"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.8"
    }
  }

  # Bucket and key are supplied at init: one key per environment, environments/<environment-id>/.
  backend "s3" {
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = merge(var.extra_tags, {
      Project         = "aws-environment-platform"
      ManagedBy       = "terraform/environment"
      Template        = "orders-api"
      TemplateVersion = local.template_version
      EnvironmentId   = var.environment_id
      RequestId       = var.request_id
    })
  }
}
