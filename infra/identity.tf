locals {
  identity_issuer   = "${local.api_public_url}/api/auth"
  identity_audience = "${local.prefix}-api"

  identity_email_from = "no-reply@${local.environment_domain}"

  identity_jwt_settings = {
    issuer   = local.identity_issuer
    audience = local.identity_audience
  }

  identity_jwt_gate_enforced   = var.identity_jwt_enabled && local.staging_gate_enabled
  identity_jwt_native_enforced = var.identity_jwt_enabled && !local.staging_gate_enabled

  users_table_arn       = module.dynamodb.table_arns["users"]
  rate_limits_table_arn = module.dynamodb.table_arns["rate-limits"]

  ephemeral_users_enabled = var.ephemeral_users_enabled && var.environment == "staging"

  identity_ephemeral_environment = local.ephemeral_users_enabled ? {
    IDENTITY_EPHEMERAL_USERS_ENABLED = "true"
  } : {}

  ephemeral_users_sweep_statements = local.ephemeral_users_enabled ? [
    {
      Sid      = "SweepEphemeralE2eUsers"
      Effect   = "Allow"
      Action   = ["dynamodb:Scan"]
      Resource = [local.users_table_arn]
    },
  ] : []

  identity_lambda_environment = merge(
    module.identity.identity_environment,
    {
      IDENTITY_ENABLED     = "true"
      IDENTITY_ENVIRONMENT = var.environment

      IDENTITY_PRODUCT_NAME      = "Spanwake"
      IDENTITY_RP_NAME           = "Spanwake"
      IDENTITY_FRONTEND_BASE_URL = module.console.frontend_url

      IDENTITY_EMAIL_FROM            = local.identity_email_from
      IDENTITY_SES_CONFIGURATION_SET = module.ses.configuration_set_name

      IDENTITY_REGISTRATION_ENABLED = "true"
      IDENTITY_OAUTH_PROVIDERS      = jsonencode([])
      IDENTITY_PASSKEYS_ENABLED     = "false"
      IDENTITY_TOTP_ENABLED         = "false"
    },
    local.identity_ephemeral_environment,
  )

  api_identity_policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid    = "ReadWriteUsersTable"
        Effect = "Allow"
        Action = [
          "dynamodb:ConditionCheckItem",
          "dynamodb:DeleteItem",
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:Query",
          "dynamodb:UpdateItem",
        ]
        Resource = [local.users_table_arn, "${local.users_table_arn}/index/*"]
      },
      {
        Sid      = "CountRateLimits"
        Effect   = "Allow"
        Action   = ["dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:UpdateItem"]
        Resource = [local.rate_limits_table_arn]
      },
      {
        Sid    = "SendIdentityMail"
        Effect = "Allow"
        Action = ["ses:SendEmail"]
        Resource = [
          "arn:aws:ses:${var.aws_region}:${data.aws_caller_identity.current.account_id}:identity/*",
          module.ses.configuration_set_arn,
        ]
      },
    ], local.ephemeral_users_sweep_statements)
  })
}

module "identity" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/identity"
  version = "2.95.2"

  name_prefix        = local.prefix
  issuer             = local.identity_issuer
  audience           = local.identity_audience
  registrable_domain = local.environment_domain

  identity_role_name = module.api_lambda.role_name
  identity_role_arn  = module.api_lambda.role_arn

  enable_mfa_encryption_key = false

  device_grant_enabled = false

  attach_role_policies = true

  point_in_time_recovery = var.environment == "production"
  deletion_protection    = var.environment == "production"

  name_tag = true
}

module "ses" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/ses-identity"
  version = "2.95.2"

  configuration_set_name = "${local.prefix}-transactional"

  domain               = local.environment_domain
  create_dkim_records  = true
  dkim_records_zone_id = local.environment_zone_id

  verified_recipients = var.ses_verified_recipients

  tags           = { Name = "${local.prefix}-transactional" }
  recipient_tags = { Name = "${local.prefix}-ses-recipient" }
}

resource "aws_iam_role_policy" "api_identity" {
  name   = "identity-users-rate-limits-and-mail"
  role   = module.api_lambda.role_name
  policy = local.api_identity_policy
}
