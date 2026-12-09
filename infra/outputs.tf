output "aws_account_id" {
  description = "AWS account ID Terraform is deploying into"
  value       = data.aws_caller_identity.current.account_id
}

output "aws_region" {
  description = "AWS region being deployed to"
  value       = data.aws_region.current.region
}

output "api_url" {
  description = "Base URL of the HTTP API"
  value       = module.api.api_url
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
  value       = aws_kms_key.main.arn
}

output "apex_zone_id" {
  description = "Hosted zone id of the apex domain, null outside production"
  value       = one(aws_route53_zone.apex[*].zone_id)
}

output "apex_zone_name_servers" {
  description = "Name servers of the apex hosted zone, null outside production"
  value       = one(aws_route53_zone.apex[*].name_servers)
}
