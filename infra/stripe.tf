variable "stripe_billing_enabled" {
  description = "Whether this workspace manages Spanwake's Stripe objects. Set as a workspace variable, not in env/*.tfvars, and only where the account holds the Terraform restricted key in the SecureString named by stripe_api_key_parameter_name: the stripe provider reads it with an ephemeral resource, so a missing parameter fails the plan. Staging takes a test-mode key; production stays false until OWN-6 activates the account for live mode and the staging billing flow passes. When false, the run reads no parameter and declares no Stripe objects."
  type        = bool
  default     = false
}

variable "stripe_api_key_parameter_name" {
  description = "Name of the SSM SecureString holding the restricted Stripe key the stripe provider authenticates with, for Spanwake's account acct_1UkxmEEXB4lm6YP1: test mode on staging, live mode on production. Put out of band through stdin from the Spanwake 1Password vault, never by Terraform. Read only when stripe_billing_enabled is true. Null names it /spanwake/stripe/terraform-api-key."
  type        = string
  default     = null

  validation {
    condition     = var.stripe_api_key_parameter_name == null || can(regex("^/[A-Za-z0-9_./-]{1,1010}$", coalesce(var.stripe_api_key_parameter_name, "/x")))
    error_message = "stripe_api_key_parameter_name must be an absolute SSM parameter name such as /spanwake/stripe/terraform-api-key."
  }
}

ephemeral "aws_ssm_parameter" "stripe_api_key" {
  count = var.stripe_billing_enabled ? 1 : 0

  arn             = "arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter${local.stripe_api_key_parameter_name}"
  with_decryption = true
}

provider "stripe" {
  api_key = one(ephemeral.aws_ssm_parameter.stripe_api_key[*].value)
}

locals {
  stripe_account_id = "acct_1UkxmEEXB4lm6YP1"

  stripe_api_key_parameter_name = coalesce(var.stripe_api_key_parameter_name, "/${local.project}/stripe/terraform-api-key")

  stripe_webhook_secret_parameter_name = "/${local.project}/${var.environment}/stripe/webhook-signing-secret"
}

resource "aws_ssm_parameter" "stripe_webhook_secret" {
  count = var.stripe_billing_enabled ? 1 : 0

  name        = local.stripe_webhook_secret_parameter_name
  description = "Stripe webhook signing secret for ${local.prefix}. The stripe-billing module writes the value when it creates the endpoint; Terraform seeds a placeholder and ignores the value."
  type        = "SecureString"
  tier        = "Standard"
  key_id      = "alias/aws/ssm"
  value       = "set-by-stripe-billing"

  lifecycle {
    ignore_changes = [value]
  }
}

module "stripe_billing" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/stripe-billing"
  version = "2.64.0"
  count   = var.stripe_billing_enabled ? 1 : 0

  product           = local.project
  environment       = var.environment
  stripe_account_id = local.stripe_account_id
  live_mode         = var.environment == "production"

  stripe_webhook_url                   = "${module.api.api_url}/billing/stripe/webhook"
  stripe_webhook_secret_parameter_name = aws_ssm_parameter.stripe_webhook_secret[0].name

  products = {
    plan = {
      name        = "Spanwake"
      description = "Hosted traces, logs and metrics: 50 GB of ingest, 30-day retention and 100 standard AI analyses a month."
      tax_code    = "txcd_10103001"
      url         = "https://${var.domain_name}"
    }
    ingest = {
      name        = "Spanwake ingest"
      description = "Telemetry ingested past the plan's 50 GB a month, billed per megabyte."
      tax_code    = "txcd_10103001"
      unit_label  = "MB"
    }
    retention_90d = {
      name        = "Spanwake 90-day retention"
      description = "90-day retention on every megabyte ingested while the tier is on."
      tax_code    = "txcd_10103001"
      unit_label  = "MB"
    }
    retention_365d = {
      name        = "Spanwake 365-day retention"
      description = "365-day retention on every megabyte ingested while the tier is on."
      tax_code    = "txcd_10103001"
      unit_label  = "MB"
    }
    analysis_standard = {
      name        = "Spanwake standard AI analyses"
      description = "Standard AI analyses past the plan's 100 a month."
      tax_code    = "txcd_10103001"
      unit_label  = "analysis"
    }
    analysis_deep = {
      name        = "Spanwake deep AI analyses"
      description = "Deep AI analyses."
      tax_code    = "txcd_10103001"
      unit_label  = "analysis"
    }
  }

  meters = {
    ingest = {
      display_name      = "Spanwake ingest (MB)"
      event_name        = "spanwake_ingest_mb"
      event_time_window = "hour"
    }
    retention_90d = {
      display_name      = "Spanwake 90-day retention (MB)"
      event_name        = "spanwake_retention_90d_mb"
      event_time_window = "hour"
    }
    retention_365d = {
      display_name      = "Spanwake 365-day retention (MB)"
      event_name        = "spanwake_retention_365d_mb"
      event_time_window = "hour"
    }
    analysis_standard = {
      display_name = "Spanwake standard AI analyses"
      event_name   = "spanwake_analysis_standard"
    }
    analysis_deep = {
      display_name = "Spanwake deep AI analyses"
      event_name   = "spanwake_analysis_deep"
    }
  }

  prices = {
    base = {
      product     = "plan"
      nickname    = "Spanwake monthly"
      lookup_key  = "spanwake_base_monthly"
      unit_amount = 2000
      recurring   = { interval = "month" }
    }
    ingest = {
      product    = "ingest"
      nickname   = "Ingest past 50 GB, $0.25 a GB"
      lookup_key = "spanwake_ingest_monthly"
      tiers_mode = "graduated"
      tiers = [
        { up_to = "50000", unit_amount = 0 },
        { up_to = "inf", unit_amount_decimal = "0.025" },
      ]
      recurring = { interval = "month", meter = "ingest" }
    }
    retention_90d = {
      product             = "retention_90d"
      nickname            = "90-day retention, $0.05 a GB"
      lookup_key          = "spanwake_retention_90d_monthly"
      unit_amount_decimal = "0.005"
      recurring           = { interval = "month", meter = "retention_90d" }
    }
    retention_365d = {
      product             = "retention_365d"
      nickname            = "365-day retention, $0.15 a GB"
      lookup_key          = "spanwake_retention_365d_monthly"
      unit_amount_decimal = "0.015"
      recurring           = { interval = "month", meter = "retention_365d" }
    }
    analysis_standard = {
      product    = "analysis_standard"
      nickname   = "Standard analyses past 100, $0.02 each"
      lookup_key = "spanwake_analysis_standard_monthly"
      tiers_mode = "graduated"
      tiers = [
        { up_to = "100", unit_amount = 0 },
        { up_to = "inf", unit_amount = 2 },
      ]
      recurring = { interval = "month", meter = "analysis_standard" }
    }
    analysis_deep = {
      product     = "analysis_deep"
      nickname    = "Deep analyses, $0.25 each"
      lookup_key  = "spanwake_analysis_deep_monthly"
      unit_amount = 25
      recurring   = { interval = "month", meter = "analysis_deep" }
    }
  }

  portal = {
    headline           = "Manage your Spanwake subscription"
    default_return_url = module.console.frontend_url
  }
}

output "stripe_account_id" {
  description = "Spanwake's Stripe account, acct_1UkxmEEXB4lm6YP1, or null when stripe_billing_enabled is false."
  value       = one(module.stripe_billing[*].stripe_account_id)
}

output "stripe_price_lookup_keys" {
  description = "Stripe price lookup keys by price key, matching backend/app/domains/billing/catalogue.py. Null when stripe_billing_enabled is false."
  value       = one(module.stripe_billing[*].price_lookup_keys)
}

output "stripe_meter_event_names" {
  description = "Stripe meter event names by meter key, matching backend/app/domains/billing/catalogue.py. Null when stripe_billing_enabled is false."
  value       = one(module.stripe_billing[*].meter_event_names)
}

output "stripe_portal_configuration_id" {
  description = "Customer portal configuration id the app passes when it creates portal sessions. Null when stripe_billing_enabled is false."
  value       = one(module.stripe_billing[*].portal_configuration_id)
}

output "stripe_webhook_secret_parameter_name" {
  description = "SSM SecureString holding the Stripe webhook signing secret, which the webhook handler reads with decryption. Null when stripe_billing_enabled is false."
  value       = one(aws_ssm_parameter.stripe_webhook_secret[*].name)
}
