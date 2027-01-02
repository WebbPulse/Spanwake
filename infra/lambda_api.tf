locals {
  dedicated_grant_tables = ["usage", "org-directory", "org-members", "users", "rate-limits"]
  api_table_arns         = [for key in sort(keys(module.dynamodb.table_arns)) : module.dynamodb.table_arns[key] if !contains(local.dedicated_grant_tables, key)]

  lambda_artifact_bucket_name = "webbpulse-lambda-artifacts-${data.aws_caller_identity.current.account_id}-${var.aws_region}"

  standupless_api_url = var.environment == "production" ? "https://api.standupless.dev" : "https://api.${var.environment}.standupless.dev"

  api_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid    = "MainTable"
        Effect = "Allow"
        Action = [
          "dynamodb:BatchGetItem",
          "dynamodb:BatchWriteItem",
          "dynamodb:ConditionCheckItem",
          "dynamodb:DeleteItem",
          "dynamodb:DescribeTable",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:Query",
          "dynamodb:UpdateItem",
        ]
        Resource = concat(
          local.api_table_arns,
          [for arn in local.api_table_arns : "${arn}/index/*"],
        )
      },
      {
        Sid    = "UsageTable"
        Effect = "Allow"
        Action = [
          "dynamodb:DeleteItem",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:Query",
          "dynamodb:UpdateItem",
        ]
        Resource = [module.dynamodb.table_arns["usage"]]
      },
      {
        Sid    = "OrgDirectoryTable"
        Effect = "Allow"
        Action = [
          "dynamodb:ConditionCheckItem",
          "dynamodb:DeleteItem",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:Query",
          "dynamodb:UpdateItem",
        ]
        Resource = [module.dynamodb.table_arns["org-directory"]]
      },
      {
        Sid    = "OrgMembersTable"
        Effect = "Allow"
        Action = [
          "dynamodb:DeleteItem",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:Query",
        ]
        Resource = [module.dynamodb.table_arns["org-members"]]
      },
    ], local.api_query_policy_statements, local.api_ingest_policy_statements)
  })
}

module "api_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-api"
  version = "2.95.2"

  name = local.prefix

  code_delivery = "ci"

  artifact = {
    s3_bucket = local.lambda_artifact_bucket_name
    s3_key    = var.bootstrap_artifact_s3_key
  }

  memory_size = 1024
  timeout     = 15

  environment_variables = merge(
    local.identity_lambda_environment,
    {
      ENVIRONMENT           = var.environment
      SERVICE_NAME          = "spanwake-api"
      DYNAMODB_TABLE_PREFIX = local.prefix
      CORS_ALLOW_ORIGINS    = jsonencode(local.frontend_urls)
      PROJECTS_INGEST_HOST  = local.ingest_host

      INGEST_FIREHOSE_STREAM_PREFIX = trimsuffix(aws_kinesis_firehose_delivery_stream.telemetry["logs"].name, "-logs")
      TELEMETRY_ATHENA_WORKGROUP    = aws_athena_workgroup.telemetry.name
      TELEMETRY_GLUE_DATABASE       = aws_glue_catalog_database.telemetry.name

      CONNECTIONS_TENANT_CMK_ARN      = module.tenant_foundation.pooled_key_arn
      CONNECTIONS_KEY_STORE_TABLE     = module.tenant_foundation.key_store_table_name
      CONNECTIONS_OAUTH_REDIRECT_URL  = "https://${local.console_host}/integrations/callback"
      CONNECTIONS_STANDUPLESS_API_URL = local.standupless_api_url
    },
    {
      for name, client_id in {
        CONNECTIONS_STANDUPLESS_CLIENT_ID = var.standupless_oauth_client_id
        CONNECTIONS_LINEAR_CLIENT_ID      = var.linear_oauth_client_id
      } : name => client_id if client_id != ""
    },
  )

  api_role = {
    inline_policies = {
      api-runtime = local.api_runtime_policy
    }
    kms_key_arns     = [module.tenant_foundation.pooled_key_arn]
    kms_via_services = ["dynamodb"]
  }

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"

  tracing_mode = "Active"

  lambda_permission_statement_id = "AllowAPIGatewayInvokeLive-api"
}

resource "aws_iam_role_policy" "github_actions_api_lambda_deploy" {
  name   = "lambda-api-deploy"
  role   = module.github_actions_role.role_name
  policy = module.api_lambda.deploy_policy_json
}
