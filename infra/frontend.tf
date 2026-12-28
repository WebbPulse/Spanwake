module "console" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/spa-frontend"
  version = "2.98.0"

  name = "${local.prefix}-console"

  cache_mode            = "forwarded_values"
  error_caching_min_ttl = 10

  index_cache_mode     = "policies"
  index_cache_policies = { cache_policy_id = "658327ea-f89d-4fab-a63d-7e88639e58f6" }

  security_headers = {
    content_security_policy = {
      mode        = "enforce"
      connect_src = [local.api_public_url]
    }
  }

  aliases             = [local.console_host]
  acm_certificate_arn = module.console_certificate.certificate_arn

  access_gate = local.staging_gate_enabled ? module.staging_access_gate[0].spa_frontend_access_gate : null

  create_dns_records  = true
  create_aaaa_records = true
  zone_id             = local.environment_zone_id
  dns_records         = { apex = local.console_host }
}
