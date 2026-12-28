module "dynamodb" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/dynamodb-tables"
  version = "2.95.2"

  name_prefix = local.prefix

  tables = {
    main = {
      attributes = [
        { name = "PK", type = "S" },
        { name = "SK", type = "S" },
        { name = "group_last_seen", type = "N" },
        { name = "group_event_count", type = "N" },
      ]
      hash_key      = "PK"
      range_key     = "SK"
      ttl_attribute = "expires_at"
      global_secondary_indexes = [
        {
          name               = "PK-group_last_seen-index"
          hash_key           = "PK"
          range_key          = "group_last_seen"
          projection_type    = "INCLUDE"
          non_key_attributes = ["project_id", "state", "origins"]
        },
        {
          name               = "PK-group_event_count-index"
          hash_key           = "PK"
          range_key          = "group_event_count"
          projection_type    = "INCLUDE"
          non_key_attributes = ["project_id", "state", "origins"]
        },
      ]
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
    users = {
      attributes = [
        { name = "id", type = "S" },
        { name = "email_lower", type = "S" },
      ]
      hash_key = "id"
      global_secondary_indexes = [
        {
          name            = "email_lower-index"
          hash_key        = "email_lower"
          projection_type = "ALL"
        },
      ]
    }
    rate-limits = {
      attributes = [
        { name = "pk", type = "S" },
      ]
      hash_key      = "pk"
      ttl_attribute = "expires_at"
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
