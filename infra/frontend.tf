module "console" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/spa-frontend"
  version = "2.64.0"

  name = "${local.prefix}-console"

  cache_mode            = "forwarded_values"
  error_caching_min_ttl = 10

  index_cache_mode     = "policies"
  index_cache_policies = { cache_policy_id = "658327ea-f89d-4fab-a63d-7e88639e58f6" }

  security_headers = {
    content_security_policy = {
      mode        = "enforce"
      connect_src = [local.api_connect_src]
    }
  }

  create_dns_records = false
}
