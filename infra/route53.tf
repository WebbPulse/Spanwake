locals {
  apex_zone_enabled = var.environment == "production"
  apex_zone_count   = local.apex_zone_enabled ? 1 : 0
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
