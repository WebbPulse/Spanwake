module "dynamodb" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/dynamodb-tables"
  version = "2.54.0"

  name_prefix = local.prefix

  tables = {
    main = {
      attributes = [
        { name = "PK", type = "S" },
        { name = "SK", type = "S" },
      ]
      hash_key      = "PK"
      range_key     = "SK"
      ttl_attribute = "expires_at"
    }
  }

  server_side_encryption = {
    enabled     = true
    kms_key_arn = aws_kms_key.main.arn
  }

  point_in_time_recovery = var.environment == "production"
  deletion_protection    = var.environment == "production"
}
