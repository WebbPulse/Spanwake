module "dynamodb" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/dynamodb-tables"
  version = "2.95.2"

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
    usage = {
      attributes = [
        { name = "pk", type = "S" },
        { name = "sk", type = "S" },
      ]
      hash_key      = "pk"
      range_key     = "sk"
      ttl_attribute = "expires_at"
    }
    org-directory = {
      attributes = [
        { name = "pk", type = "S" },
        { name = "sk", type = "S" },
      ]
      hash_key      = "pk"
      range_key     = "sk"
      ttl_attribute = "expires_at"
    }
    org-members = {
      attributes = [
        { name = "pk", type = "S" },
        { name = "sk", type = "S" },
      ]
      hash_key  = "pk"
      range_key = "sk"
    }
    api-keys = {
      attributes = [
        { name = "key_hash", type = "S" },
        { name = "user_id", type = "S" },
        { name = "tenant_id", type = "S" },
        { name = "created_at", type = "S" },
      ]
      hash_key = "key_hash"
      global_secondary_indexes = [
        {
          name            = "user_id-created_at-index"
          hash_key        = "user_id"
          range_key       = "created_at"
          projection_type = "ALL"
        },
        {
          name            = "tenant_id-created_at-index"
          hash_key        = "tenant_id"
          range_key       = "created_at"
          projection_type = "ALL"
        },
      ]
    }
  }

  server_side_encryption = {
    enabled     = true
    kms_key_arn = module.tenant_foundation.pooled_key_arn
  }

  point_in_time_recovery = var.environment == "production"
  deletion_protection    = var.environment == "production"
}
