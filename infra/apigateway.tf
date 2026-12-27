locals {
  ingest_route = { integration = "api", authorization_type = "NONE" }
}

module "api" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/http-api"
  version = "2.95.2"

  name = "${local.prefix}-api"

  integrations = {
    api = module.api_lambda.http_api_integration
  }

  default_integration = null

  routes = {
    "GET /health" = { integration = "api", authorization_type = "NONE" }
    "GET /"       = { integration = "api" }

    "POST /v1/query/logs"                                                   = { integration = "api" }
    "POST /v1/query/traces"                                                 = { integration = "api" }
    "POST /v1/query/histograms"                                             = { integration = "api" }
    "POST /v1/query/errors"                                                 = { integration = "api" }
    "POST /v1/query/latency"                                                = { integration = "api" }
    "GET /v1/query/{query_id}"                                              = { integration = "api" }
    "GET /v1/query/{query_id}/results"                                      = { integration = "api" }
    "GET /v1/billing/plan"                                                  = { integration = "api" }
    "POST /v1/analysis/traces/{trace_id}/explain"                           = { integration = "api" }
    "POST /v1/orgs"                                                         = { integration = "api" }
    "POST /v1/orgs/{org_id}/projects"                                       = { integration = "api" }
    "GET /v1/orgs/{org_id}/projects"                                        = { integration = "api" }
    "GET /v1/orgs/{org_id}/projects/{project_id}"                           = { integration = "api" }
    "POST /v1/orgs/{org_id}/projects/{project_id}/api-keys"                 = { integration = "api" }
    "GET /v1/orgs/{org_id}/projects/{project_id}/api-keys"                  = { integration = "api" }
    "POST /v1/orgs/{org_id}/projects/{project_id}/api-keys/{key_id}/rotate" = { integration = "api" }
    "DELETE /v1/orgs/{org_id}/projects/{project_id}/api-keys/{key_id}"      = { integration = "api" }
    "GET /v1/orgs/{org_id}/error-groups"                                    = { integration = "api" }
    "GET /v1/orgs/{org_id}/error-groups/{group_id}"                         = { integration = "api" }
    "PATCH /v1/orgs/{org_id}/error-groups/{group_id}"                       = { integration = "api" }
    "GET /v1/orgs/{org_id}/error-groups/{group_id}/hourly"                  = { integration = "api" }

    "POST /v1/logs"      = local.ingest_route
    "POST /v1/traces"    = local.ingest_route
    "POST /api/{proxy+}" = local.ingest_route
  }

  authorizer_id = local.staging_gate_enabled ? module.staging_access_gate[0].http_api_authorizer_id : null

  throttling_burst_limit = 200
  throttling_rate_limit  = 100

  access_log_retention_days = 7

  lambda_permission_statement_id = "AllowAPIGatewayInvoke"

  domain_name                  = local.api_host
  certificate_arn              = module.api_certificate.certificate_arn
  zone_id                      = local.environment_zone_id
  dns_record_enabled           = true
  disable_execute_api_endpoint = true

  access_log_format = {
    requestId               = "$context.requestId"
    ip                      = "$context.identity.sourceIp"
    requestTime             = "$context.requestTime"
    httpMethod              = "$context.httpMethod"
    routeKey                = "$context.routeKey"
    path                    = "$context.path"
    status                  = "$context.status"
    responseLength          = "$context.responseLength"
    integrationErrorMessage = "$context.integrationErrorMessage"
    integrationLatency      = "$context.integrationLatency"
  }

  cors_configuration = {
    allow_origins = local.frontend_urls
    allow_methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    allow_headers = [
      "Accept",
      "Accept-Language",
      "Authorization",
      "Content-Language",
      "Content-Type",
      "Origin",
      "X-Request-ID",
      "X-Retry-Attempt",
    ]
    allow_credentials = true
    max_age           = 86400
  }
}

resource "aws_apigatewayv2_domain_name" "ingest" {
  domain_name = local.ingest_host

  domain_name_configuration {
    certificate_arn = module.api_certificate.certificate_arn
    endpoint_type   = "REGIONAL"
    security_policy = "TLS_1_2"
  }
}

resource "aws_apigatewayv2_api_mapping" "ingest" {
  api_id      = module.api.api_id
  domain_name = aws_apigatewayv2_domain_name.ingest.id
  stage       = module.api.stage_id
}

resource "aws_route53_record" "ingest" {
  for_each = toset(["A", "AAAA"])

  zone_id = local.environment_zone_id
  name    = local.ingest_host
  type    = each.value

  alias {
    name                   = aws_apigatewayv2_domain_name.ingest.domain_name_configuration[0].target_domain_name
    zone_id                = aws_apigatewayv2_domain_name.ingest.domain_name_configuration[0].hosted_zone_id
    evaluate_target_health = false
  }
}
