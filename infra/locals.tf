locals {
  project = "spanwake"

  prefix = "${local.project}-${var.environment}"

  common_tags = {
    Project     = local.project
    Environment = var.environment
    ManagedBy   = "terraform"
  }

  github_repository_subject = "repo:WebbPulse@185014056/Spanwake@1489611338"

  api_connect_src = "https://*.execute-api.${var.aws_region}.amazonaws.com"

  frontend_urls = [module.console.frontend_url]
}
