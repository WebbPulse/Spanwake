variable "aws_region" {
  description = "Primary AWS region for the stack."
  type        = string
  default     = "us-west-2"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.aws_region))
    error_message = "aws_region must be an AWS region name such as us-west-2."
  }
}

variable "environment" {
  description = "Deployment environment (production, staging)"
  type        = string
  default     = "production"

  validation {
    condition     = contains(["production", "staging"], var.environment)
    error_message = "environment must be 'production' or 'staging'"
  }
}

variable "aws_account_id" {
  description = "AWS account this workspace must deploy into: production 244525753875; staging is the Spanwake Staging account, which does not exist yet. The plan fails if the run role resolves to any other account."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account id."
  }

  validation {
    condition     = (var.environment == "production") == (var.aws_account_id == "244525753875")
    error_message = "environment and aws_account_id disagree: production deploys only into 244525753875, and staging never does."
  }
}

# tflint-ignore: terraform_unused_declarations
variable "staging_profile" {
  description = "How much of the stack this environment provisions. 'none' switches the environment off."
  type        = string
  default     = "full"

  validation {
    condition     = contains(["none", "reduced", "full"], var.staging_profile)
    error_message = "staging_profile must be one of 'none', 'reduced', or 'full'."
  }

  validation {
    condition     = var.staging_profile != "none"
    error_message = "Refusing to plan: staging_profile is 'none', so this environment is switched off and no resources should be created in it. To stand this environment up, change staging_profile to 'reduced' or 'full' on the workspace in WebbPulse-Platform."
  }
}

variable "bootstrap_artifact_s3_key" {
  description = "Key of the zip, in this account's Lambda artifact bucket, that the API function is created from. It must already exist when the function is created; the module ignores it afterwards because the deploy workflow publishes the code. The deploy workflow seeds the bootstrap.zip key."
  type        = string
  default     = "lambda/spanwake-api/bootstrap.zip"

  validation {
    condition     = can(regex("^lambda/spanwake-api/[A-Za-z0-9._-]+\\.zip$", var.bootstrap_artifact_s3_key))
    error_message = "bootstrap_artifact_s3_key must be a zip under lambda/spanwake-api/, the prefix the zip build uploads to."
  }
}

variable "domain_name" {
  description = "Registered apex domain. Production owns its hosted zone; staging will serve staging.<domain_name> from a delegated child zone."
  type        = string
  default     = "spanwake.dev"
}

# tflint-ignore: terraform_unused_declarations
variable "parent_route53_zone_id" {
  description = "Hosted zone id of <domain_name> in the production account. Staging will write the NS delegation for staging.<domain_name> into it. Pushed to the staging workspace by WebbPulse-Platform; unused until the delegation lands."
  type        = string
  default     = null
  nullable    = true
}
