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
  description = "AWS account this workspace must deploy into: production 244525753875, staging 004170646619. The plan fails if the run role resolves to any other account."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account id."
  }

  validation {
    condition     = var.aws_account_id == (var.environment == "production" ? "244525753875" : "004170646619")
    error_message = "environment and aws_account_id disagree: production deploys only into 244525753875 and staging only into 004170646619."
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

variable "parent_route53_zone_id" {
  description = "Hosted zone id of <domain_name> in the production account. Staging writes the NS delegation for staging.<domain_name> into it. Pushed to the staging workspace by WebbPulse-Platform."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.environment != "staging" || var.parent_route53_zone_id != null
    error_message = "parent_route53_zone_id must be set on staging: staging.<domain_name> is delegated from the parent zone owned by the production workspace. WebbPulse-Platform pushes it to the workspace."
  }
}

variable "route53_write_role_arn" {
  description = "IAM role in the production account assumed to write the NS delegation for staging.<domain_name> into parent_route53_zone_id. Pushed to the staging workspace by WebbPulse-Platform; null configures no cross-account provider."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.environment != "staging" || var.route53_write_role_arn != null
    error_message = "route53_write_role_arn must be set on staging: the NS delegation for staging.<domain_name> is written into the parent zone through that role. WebbPulse-Platform pushes it to the workspace."
  }
}

variable "route53_read_role_arn" {
  description = "Read-only counterpart of route53_write_role_arn, assumed instead of it during plans on the WebbPulse control plane. Pushed by WebbPulse-Platform next to the writer; null when the writer is null."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.route53_write_role_arn == null || var.route53_read_role_arn != null
    error_message = "route53_read_role_arn must be set whenever route53_write_role_arn is: plans on the WebbPulse control plane assume the reader. WebbPulse-Platform pushes both to the workspace."
  }
}

variable "webbpulse_run_phase" {
  description = "Run phase the WebbPulse control plane exports as TF_VAR_webbpulse_run_phase: plan or apply. Plans assume route53_read_role_arn and applies route53_write_role_arn. Ephemeral so a saved plan never carries plan into its apply, and defaulted to apply so a run that never sets it keeps the writer."
  type        = string
  default     = "apply"
  ephemeral   = true

  validation {
    condition     = contains(["plan", "apply"], var.webbpulse_run_phase)
    error_message = "webbpulse_run_phase must be plan or apply."
  }
}

variable "staging_access_gate" {
  description = "Put the staging console and the console API behind the shared staging access gate: a Cognito sign-in in front of the console distribution and a REQUEST authorizer on every API route except the token-authenticated ingest routes. WebbPulse-Platform sets this on staging workspaces only; production never receives it and every gate resource is skipped there."
  type        = bool
  default     = false

  validation {
    condition     = !var.staging_access_gate || var.environment == "staging"
    error_message = "staging_access_gate is for staging only: on production it would put a sign-in wall in front of every customer."
  }
}

variable "staging_access_users" {
  description = "Lowercase email addresses allowed through the staging access gate; each becomes an invited Cognito user. WebbPulse-Platform sets this on staging workspaces only; production never receives it."
  type        = list(string)
  default     = []

  validation {
    condition     = !var.staging_access_gate || length(var.staging_access_users) > 0
    error_message = "staging_access_users must list at least one email when staging_access_gate is true. An empty list is a gate nobody can open."
  }

  validation {
    condition     = alltrue([for email in var.staging_access_users : can(regex("^[a-z0-9._%+-]+@[a-z0-9-]+(\\.[a-z0-9-]+)+$", email))])
    error_message = "Every staging_access_users entry must be a lowercase email address: Cognito usernames are the email as written and the gate compares the signed-in address against a lowercased list."
  }

  validation {
    condition     = length(distinct(var.staging_access_users)) == length(var.staging_access_users)
    error_message = "staging_access_users lists an address twice; the gate creates one Cognito user per address."
  }
}

variable "identity_jwt_enabled" {
  description = "Whether a verified identity access token is required on every console route: the HTTP API's native JWT authorizer in production, the staging access gate's identity check on staging. API Gateway fetches <issuer>/.well-known/openid-configuration during CreateAuthorizer, so the authorizer is ordered after the function, identity module and role policy it needs. Set false only to get past an apply whose CreateAuthorizer raced the first deploy, then set it back; while false those routes reach the app, whose claims dependency refuses every request with 401."
  type        = bool
  default     = true
  nullable    = false
}

variable "ephemeral_users_enabled" {
  description = "Whether the API mounts the admin-only ephemeral e2e user routes under /api/auth/e2e/users, the API role may Scan the users table to sweep leftovers, and the deploy role may sign the admin token that calls them with the active identity signing key. The deployed e2e suite then creates its own throwaway user and deletes it at the end. Staging only: every other environment ignores it."
  type        = bool
  default     = false
  nullable    = false
}

variable "ses_verified_recipients" {
  description = "Addresses to verify as SES recipients while the account is in the SES sandbox, so sign-up and reset mail reaches them. Empty once the account has production access."
  type        = list(string)
  default     = []
  nullable    = false

  validation {
    condition     = alltrue([for address in var.ses_verified_recipients : can(regex("^[^@[:space:]]+@[^@[:space:]]+$", address))])
    error_message = "ses_verified_recipients must be email addresses."
  }
}

variable "firehose_buffering_seconds" {
  description = "Seconds Firehose holds telemetry before it writes a Parquet file, unless the 64 MiB size limit is reached first. Shorter makes new telemetry queryable sooner and writes more, smaller files. Staging shortens it so the deployed e2e suite can put several files in one hour for compaction."
  type        = number
  default     = 240
  nullable    = false

  validation {
    condition     = var.firehose_buffering_seconds >= 60 && var.firehose_buffering_seconds <= 900 && floor(var.firehose_buffering_seconds) == var.firehose_buffering_seconds
    error_message = "firehose_buffering_seconds must be a whole number from 60 to 900; dynamic partitioning accepts no less than 60."
  }
}

variable "standupless_oauth_client_id" {
  description = "Spanwake's public OAuth client id at Standupless, which signs in with PKCE and has no secret. Empty until the client is registered; connecting Standupless then answers 503."
  type        = string
  default     = ""
  nullable    = false

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]*$", var.standupless_oauth_client_id))
    error_message = "standupless_oauth_client_id must hold only letters, digits, dots, underscores and hyphens."
  }
}

variable "linear_oauth_client_id" {
  description = "Spanwake's public OAuth client id at Linear, which signs in with PKCE and has no secret. Empty until the client is registered; connecting Linear then answers 503."
  type        = string
  default     = ""
  nullable    = false

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]*$", var.linear_oauth_client_id))
    error_message = "linear_oauth_client_id must hold only letters, digits, dots, underscores and hyphens."
  }
}
