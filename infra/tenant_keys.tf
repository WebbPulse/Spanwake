module "tenant_foundation" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/tenant-foundation"
  version = "2.97.0"

  product     = local.project
  environment = var.environment

  key_service_role_names = [module.api_lambda.role_name]

  stripe_webhook_enabled = var.stripe_billing_enabled
  service_role_names     = var.stripe_billing_enabled ? [module.api_lambda.role_name] : []

  tags = local.common_tags
}

moved {
  from = aws_kms_key.main
  to   = module.tenant_foundation.aws_kms_key.pooled
}

moved {
  from = aws_kms_alias.main
  to   = module.tenant_foundation.aws_kms_alias.pooled
}

removed {
  from = aws_ssm_parameter.stripe_webhook_secret

  lifecycle {
    destroy = false
  }
}
