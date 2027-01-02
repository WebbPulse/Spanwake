locals {
  scan_settlement_function_name = "${local.prefix}-scan-settlement"

  scan_settlement_function_arn = "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.scan_settlement_function_name}"

  scan_settlement_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "OrgScans"
        Effect = "Allow"
        Action = [
          "dynamodb:DeleteItem",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:Query",
          "dynamodb:UpdateItem",
        ]
        Resource = [module.dynamodb.table_arns["main"]]
        Condition = {
          "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["QUERY_SCAN#*"] }
          Null                      = { "dynamodb:LeadingKeys" = "false" }
        }
      },
      {
        Sid      = "OrgsWithUncountedScans"
        Effect   = "Allow"
        Action   = ["dynamodb:DeleteItem", "dynamodb:Query"]
        Resource = [module.dynamodb.table_arns["main"]]
        Condition = {
          "ForAllValues:StringEquals" = { "dynamodb:LeadingKeys" = ["QUERY_SCAN_ORGS"] }
          Null                        = { "dynamodb:LeadingKeys" = "false" }
        }
      },
      {
        Sid      = "ReadFinishedQueries"
        Effect   = "Allow"
        Action   = ["athena:GetQueryExecution"]
        Resource = [aws_athena_workgroup.telemetry.arn]
      },
    ]
  })
}

module "scan_settlement" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.95.2"

  function_name = local.scan_settlement_function_name
  description   = "Counts the bytes scanned by finished queries whose status nobody read"
  runtime       = "python3.13"
  handler       = "app.scan_settlement_lambda.handler"
  architectures = ["arm64"]
  memory_size   = 512
  timeout       = 300

  code = {
    s3_bucket = local.lambda_artifact_bucket_name
    s3_key    = var.bootstrap_artifact_s3_key
  }

  environment_variables = {
    DYNAMODB_TABLE_PREFIX      = local.prefix
    ENVIRONMENT                = var.environment
    SERVICE_NAME               = "spanwake-scan-settlement"
    TELEMETRY_ATHENA_WORKGROUP = aws_athena_workgroup.telemetry.name
    TELEMETRY_GLUE_DATABASE    = aws_glue_catalog_database.telemetry.name
  }

  kms_key_arns     = [module.tenant_foundation.pooled_key_arn]
  kms_via_services = ["dynamodb.${var.aws_region}.amazonaws.com"]

  enable_log_write      = true
  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  tracing_mode          = "Active"
}

resource "aws_lambda_alias" "scan_settlement" {
  name             = "live"
  function_name    = module.scan_settlement.function_name
  function_version = module.scan_settlement.version

  lifecycle {
    ignore_changes = [function_version]
  }
}

resource "aws_iam_role_policy" "scan_settlement" {
  name   = "scan-settlement-runtime"
  role   = module.scan_settlement.role_name
  policy = local.scan_settlement_policy
}

data "aws_iam_policy_document" "scan_settlement_scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "scan_settlement_scheduler" {
  name               = "${local.prefix}-scan-settlement-scheduler"
  description        = "Assumed by EventBridge Scheduler to invoke the scan settlement function"
  assume_role_policy = data.aws_iam_policy_document.scan_settlement_scheduler_assume.json
}

resource "aws_iam_role_policy" "scan_settlement_scheduler_invoke" {
  name = "invoke-scan-settlement"
  role = aws_iam_role.scan_settlement_scheduler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeScanSettlement"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = [aws_lambda_alias.scan_settlement.arn]
      },
    ]
  })
}

resource "aws_scheduler_schedule" "scan_settlement" {
  name        = local.scan_settlement_function_name
  description = "Counts the scans of finished queries whose status nobody read"
  state       = "ENABLED"

  schedule_expression          = "rate(15 minutes)"
  schedule_expression_timezone = "UTC"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_alias.scan_settlement.arn
    role_arn = aws_iam_role.scan_settlement_scheduler.arn
    input    = jsonencode({})

    retry_policy {
      maximum_retry_attempts       = 0
      maximum_event_age_in_seconds = 900
    }
  }

  depends_on = [aws_iam_role_policy.scan_settlement_scheduler_invoke]
}

resource "aws_iam_role_policy" "github_actions_scan_settlement_deploy" {
  name = "scan-settlement-deploy"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "PublishCode"
        Effect = "Allow"
        Action = [
          "lambda:GetAlias",
          "lambda:GetFunction",
          "lambda:GetFunctionConfiguration",
          "lambda:PublishVersion",
          "lambda:UpdateAlias",
          "lambda:UpdateFunctionCode",
        ]
        Resource = [local.scan_settlement_function_arn, "${local.scan_settlement_function_arn}:*"]
      },
    ]
  })
}

output "scan_settlement_function_name" {
  description = "The scan settlement function, which the backend deploy publishes the API zip to and moves its live alias."
  value       = module.scan_settlement.function_name
}
