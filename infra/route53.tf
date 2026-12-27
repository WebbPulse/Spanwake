locals {
  apex_zone_enabled = var.environment == "production"
  apex_zone_count   = local.apex_zone_enabled ? 1 : 0

  staging_zone_enabled = var.environment == "staging"

  environment_zone_id = local.apex_zone_enabled ? one(aws_route53_zone.apex[*].zone_id) : module.staging_dns.zone_id
}

data "aws_route53_zone" "registered_apex" {
  count = local.apex_zone_count

  name         = var.domain_name
  private_zone = false
}

import {
  for_each = local.apex_zone_enabled ? toset([var.domain_name]) : toset([])

  to = aws_route53_zone.apex[0]
  id = data.aws_route53_zone.registered_apex[0].zone_id
}

resource "aws_route53_zone" "apex" {
  count = local.apex_zone_count

  name    = var.domain_name
  comment = "HostedZone created by Route53 Registrar"
}

module "staging_dns" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/staging-dns"
  version = "2.95.2"

  providers = {
    aws        = aws
    aws.parent = aws.parent_dns
  }

  enabled        = local.staging_zone_enabled
  zone_name      = "staging.${var.domain_name}"
  delegate       = local.staging_zone_enabled
  parent_zone_id = var.parent_route53_zone_id
}

module "console_certificate" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/acm-certificate"
  version = "2.95.2"

  providers = {
    aws         = aws.use1
    aws.records = aws
  }

  enabled     = true
  domain_name = local.console_host
  zone_id     = local.environment_zone_id
}

module "api_certificate" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/acm-certificate"
  version = "2.95.2"

  providers = {
    aws         = aws
    aws.records = aws
  }

  enabled                   = true
  domain_name               = local.api_host
  subject_alternative_names = [local.ingest_host]
  zone_id                   = local.environment_zone_id
}
