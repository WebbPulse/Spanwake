locals {
  compaction_function_name   = "${local.prefix}-compaction"
  compaction_timeout_seconds = 900

  compaction_function_arn = "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.compaction_function_name}"

  compaction_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "TelemetryBucketList"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [module.telemetry_bucket.bucket_arn]
      },
      {
        Sid      = "TelemetryPartitions"
        Effect   = "Allow"
        Action   = ["s3:DeleteObject", "s3:GetObject", "s3:PutObject"]
        Resource = local.telemetry_data_object_arns
      },
      {
        Sid      = "CompactionLease"
        Effect   = "Allow"
        Action   = ["s3:DeleteObject", "s3:GetObject", "s3:PutObject"]
        Resource = ["${module.telemetry_bucket.bucket_arn}/_leases/compaction"]
      },
      {
        Sid      = "TelemetryKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = [module.tenant_foundation.pooled_key_arn]
        Condition = {
          StringEquals = { "kms:ViaService" = "s3.${var.aws_region}.amazonaws.com" }
          StringLike   = { "kms:EncryptionContext:aws:s3:arn" = "${module.telemetry_bucket.bucket_arn}*" }
        }
      },
    ]
  })
}

module "compaction" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.95.2"

  function_name = local.compaction_function_name
  description   = "Merges each closed hour's small Parquet files in the telemetry bucket into large ones"
  runtime       = "python3.13"
  handler       = "app.compaction_lambda.handler"
  architectures = ["arm64"]
  memory_size   = 2048
  timeout       = local.compaction_timeout_seconds

  ephemeral_storage_size = 4096

  code = {
    s3_bucket = local.lambda_artifact_bucket_name
    s3_key    = var.bootstrap_artifact_s3_key
  }

  environment_variables = {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "spanwake-compaction"
    TELEMETRY_BUCKET_NAME = module.telemetry_bucket.bucket
  }

  enable_log_write      = true
  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  tracing_mode          = "Active"
}

resource "aws_lambda_alias" "compaction" {
  name             = "live"
  function_name    = module.compaction.function_name
  function_version = module.compaction.version

  lifecycle {
    ignore_changes = [function_version]
  }
}

resource "aws_iam_role_policy" "compaction" {
  name   = "compaction-runtime"
  role   = module.compaction.role_name
  policy = local.compaction_policy
}

data "aws_iam_policy_document" "compaction_scheduler_assume" {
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

resource "aws_iam_role" "compaction_scheduler" {
  name               = "${local.prefix}-compaction-scheduler"
  description        = "Assumed by EventBridge Scheduler to invoke the compaction function every hour"
  assume_role_policy = data.aws_iam_policy_document.compaction_scheduler_assume.json
}

resource "aws_iam_role_policy" "compaction_scheduler_invoke" {
  name = "invoke-compaction"
  role = aws_iam_role.compaction_scheduler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeCompaction"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = [aws_lambda_alias.compaction.arn]
      },
    ]
  })
}

resource "aws_scheduler_schedule" "compaction" {
  name        = local.compaction_function_name
  description = "Compacts the most recent closed hours of stored telemetry"
  state       = "ENABLED"

  schedule_expression          = "cron(20 * * * ? *)"
  schedule_expression_timezone = "UTC"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_alias.compaction.arn
    role_arn = aws_iam_role.compaction_scheduler.arn
    input    = jsonencode({ lookback_hours = 3 })

    retry_policy {
      maximum_retry_attempts       = 0
      maximum_event_age_in_seconds = 3600
    }
  }

  depends_on = [aws_iam_role_policy.compaction_scheduler_invoke]
}

resource "aws_iam_role_policy" "github_actions_compaction_deploy" {
  name = "compaction-deploy"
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
        Resource = [local.compaction_function_arn, "${local.compaction_function_arn}:*"]
      },
      {
        Sid      = "ReadArtifacts"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource = ["${local.lambda_artifact_bucket_arn}/lambda/spanwake-compaction/*"]
      },
    ]
  })
}

output "compaction_function_name" {
  description = "The compaction function, which the backend deploy publishes the spanwake-compaction zip to and moves its live alias."
  value       = module.compaction.function_name
}
