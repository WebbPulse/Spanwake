output "aws_account_id" {
  description = "AWS account ID Terraform is deploying into"
  value       = data.aws_caller_identity.current.account_id
}

output "aws_region" {
  description = "AWS region being deployed to"
  value       = data.aws_region.current.region
}

output "api_url" {
  description = "Base URL of the console API, https://api.<environment domain>; the execute-api endpoint is disabled"
  value       = module.api.api_url
}

output "ingest_url" {
  description = "Base URL OTLP exporters and Sentry SDKs send to, https://ingest.<environment domain>; outside the staging access gate, authenticated by project tokens"
  value       = "https://${aws_apigatewayv2_domain_name.ingest.domain_name}"
}

output "api_function_name" {
  description = "Name of the API Lambda function, used by the deploy workflow to publish code"
  value       = module.api_lambda.function_name
}

output "api_alias_name" {
  description = "Alias the deploy workflow moves to each newly published API version"
  value       = module.api_lambda.alias_name
}

output "dynamodb_table_names" {
  description = "Short table key to full DynamoDB table name"
  value       = module.dynamodb.table_names
}

output "console_url" {
  description = "Public URL of the console frontend"
  value       = module.console.frontend_url
}

output "console_bucket_name" {
  description = "S3 bucket the console deploy syncs into"
  value       = module.console.bucket_name
}

output "console_distribution_id" {
  description = "CloudFront distribution ID of the console, invalidated after each deploy"
  value       = module.console.distribution_id
}

output "github_actions_role_arn" {
  description = "Role the staging and production GitHub Environments assume to deploy, the value of AWS_DEPLOY_ROLE_ARN"
  value       = module.github_actions_role.role_arn
}

output "github_actions_ci_role_arn" {
  description = "Read-only CodeArtifact role pull request CI assumes, the value of CI_AWS_ROLE_ARN"
  value       = module.github_actions_ci_role.role_arn
}

output "kms_key_arn" {
  description = "ARN of the environment's shared KMS key, which encrypts every tenant's data at rest"
  value       = module.tenant_foundation.pooled_key_arn
}

output "apex_zone_id" {
  description = "Hosted zone id of the apex domain, null outside production"
  value       = one(aws_route53_zone.apex[*].zone_id)
}

output "apex_zone_name_servers" {
  description = "Name servers of the apex hosted zone, null outside production"
  value       = one(aws_route53_zone.apex[*].name_servers)
}

output "staging_access_gate_hosted_ui" {
  description = "Cognito hosted UI base URL of the staging access gate (null when the gate is off)"
  value       = one(module.staging_access_gate[*].hosted_ui_domain)
}

output "staging_access_gate_user_pool_id" {
  description = "Cognito user pool id of the staging access gate (null when the gate is off)"
  value       = one(module.staging_access_gate[*].user_pool_id)
}

output "staging_access_gate_ssm_parameter_name" {
  description = "SSM SecureString holding the x-origin-verify value (null when the gate is off). Value for E2E_GATE_SSM_PARAMETER on the staging GitHub Environment; the suite reads it with decryption and never prints it."
  value       = one(module.staging_access_gate[*].origin_verify_ssm_parameter_name)
}

output "e2e_gate_signing_key_ssm_parameter_name" {
  description = "SSM SecureString holding the gate's CloudFront cookie signing key, set as the E2E_GATE_SIGNING_KEY_SSM_PARAMETER environment variable. Null when the gate is off"
  value       = one(module.staging_access_gate[*].signing_key_ssm_parameter_name)
}

output "e2e_gate_key_pair_id" {
  description = "CloudFront public key id the gate trusts, set as the E2E_GATE_KEY_PAIR_ID environment variable. Null when the gate is off"
  value       = one(module.staging_access_gate[*].signing_key_pair_id)
}

output "e2e_gate_cookie_domain" {
  description = "Domain the gate's signed cookies are scoped to, set as the E2E_GATE_COOKIE_DOMAIN environment variable. Null when the gate is off"
  value       = one(module.staging_access_gate[*].cookie_domain)
}

output "identity_issuer" {
  description = "The identity issuer, byte for byte the iss claim of every console access token."
  value       = local.identity_issuer
}

output "identity_audience" {
  description = "The aud claim the console API's authorizer requires."
  value       = local.identity_audience
}

output "identity_jwt_authorizer_id" {
  description = "Id of the HTTP API's native JWT authorizer; null on staging, where the access gate verifies the token, and while identity_jwt_enabled is false."
  value       = module.api.identity_jwt_authorizer_id
}

output "identity_table_names" {
  description = "Names of the identity module's DynamoDB tables, keyed by logical name."
  value       = module.identity.table_names
}

output "e2e_identity_route_keys" {
  description = "JSON list of the API route keys that require an identity access token, for the e2e suite to probe."
  value       = jsonencode(module.api.identity_jwt_route_keys)
}
