module "staging_access_gate" {
  count = local.staging_gate_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/staging-access-gate"
  version = "2.97.0"

  name           = local.prefix
  cookie_domain  = local.console_host
  site_host      = local.console_host
  allowed_emails = var.staging_access_users

  http_api_id       = module.api.api_id
  http_api_attached = true

  identity_jwt = local.identity_jwt_gate_enforced ? merge(local.identity_jwt_settings, {
    signing_public_keys = module.identity.signing_public_keys_pem
  }) : null
  identity_jwt_route_keys = local.identity_jwt_gate_enforced ? module.api.identity_jwt_route_keys : []
}
