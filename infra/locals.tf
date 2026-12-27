locals {
  project = "spanwake"

  prefix = "${local.project}-${var.environment}"

  common_tags = {
    Project     = local.project
    Environment = var.environment
    ManagedBy   = "terraform"
  }

  github_repository_subject = "repo:WebbPulse@185014056/Spanwake@1489611338"

  frontend_urls = [module.console.frontend_url]

  environment_domain = var.environment == "production" ? var.domain_name : "${var.environment}.${var.domain_name}"

  console_host = local.environment_domain
  api_host     = "api.${local.environment_domain}"
  ingest_host  = "ingest.${local.environment_domain}"

  api_public_url = "https://${local.api_host}"

  staging_gate_enabled = var.environment == "staging" && var.staging_access_gate
  staging_gate_count   = local.staging_gate_enabled ? 1 : 0
}
