locals {
  telemetry_bucket_name = "${local.prefix}-telemetry-${data.aws_caller_identity.current.account_id}"
  telemetry_database    = replace(local.prefix, "-", "_")
  telemetry_signals     = toset(["logs", "spans"])
  retention_tiers       = [30, 90, 365]

  athena_results_prefix = "athena-results/"
  firehose_error_prefix = "errors/"

  telemetry_columns = [
    { name = "timestamp", type = "bigint" },
    { name = "tenant_id", type = "string" },
    { name = "service", type = "string" },
    { name = "environment", type = "string" },
    { name = "severity", type = "string" },
    { name = "body", type = "string" },
    { name = "trace_id", type = "string" },
    { name = "span_id", type = "string" },
    { name = "parent_span_id", type = "string" },
    { name = "name", type = "string" },
    { name = "duration_ns", type = "bigint" },
    { name = "status", type = "string" },
    { name = "attributes", type = "map<string,string>" },
    { name = "resource", type = "map<string,string>" },
    { name = "project_id", type = "string" },
    { name = "trace_state", type = "string" },
    { name = "kind", type = "string" },
    { name = "status_message", type = "string" },
    { name = "scope_name", type = "string" },
    { name = "scope_version", type = "string" },
    { name = "events", type = "string" },
    { name = "links", type = "string" },
  ]

  telemetry_partition_keys = ["ret", "tenant", "signal", "dt", "hour"]

  telemetry_location_template = "s3://${local.telemetry_bucket_name}/ret=$${ret}/tenant=$${tenant}/signal=$${signal}/dt=$${dt}/hour=$${hour}/"

  telemetry_table_arns = [for signal in local.telemetry_signals : "arn:aws:glue:${var.aws_region}:${data.aws_caller_identity.current.account_id}:table/${local.telemetry_database}/${signal}"]
  telemetry_glue_catalog_arns = concat(
    [
      "arn:aws:glue:${var.aws_region}:${data.aws_caller_identity.current.account_id}:catalog",
      "arn:aws:glue:${var.aws_region}:${data.aws_caller_identity.current.account_id}:database/${local.telemetry_database}",
    ],
    local.telemetry_table_arns,
  )

  telemetry_data_object_arns = [for tier in local.retention_tiers : "${module.telemetry_bucket.bucket_arn}/ret=${tier}/*"]

  api_query_policy_statements = [
    {
      Sid    = "AthenaWorkgroup"
      Effect = "Allow"
      Action = [
        "athena:GetQueryExecution",
        "athena:GetQueryResults",
        "athena:StartQueryExecution",
        "athena:StopQueryExecution",
      ]
      Resource = [aws_athena_workgroup.telemetry.arn]
    },
    {
      Sid      = "TelemetryCatalogRead"
      Effect   = "Allow"
      Action   = ["glue:GetDatabase", "glue:GetPartitions", "glue:GetTable"]
      Resource = local.telemetry_glue_catalog_arns
    },
    {
      Sid      = "TelemetryBucketList"
      Effect   = "Allow"
      Action   = ["s3:GetBucketLocation", "s3:ListBucket"]
      Resource = [module.telemetry_bucket.bucket_arn]
    },
    {
      Sid      = "TelemetryDataRead"
      Effect   = "Allow"
      Action   = ["s3:GetObject"]
      Resource = local.telemetry_data_object_arns
    },
    {
      Sid      = "AthenaResults"
      Effect   = "Allow"
      Action   = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
      Resource = ["${module.telemetry_bucket.bucket_arn}/${local.athena_results_prefix}*"]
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
}

module "telemetry_bucket" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/s3-bucket"
  version = "2.95.2"

  bucket            = local.telemetry_bucket_name
  force_destroy     = false
  versioning_status = "Suspended"
  kms_key_arn       = module.tenant_foundation.pooled_key_arn

  lifecycle_rules = merge(
    {
      for tier in local.retention_tiers : "retention-${tier}" => {
        prefix                                 = "ret=${tier}/"
        expiration_days                        = tier
        abort_incomplete_multipart_upload_days = 1
      }
    },
    {
      athena-results = {
        prefix                                 = local.athena_results_prefix
        expiration_days                        = 1
        abort_incomplete_multipart_upload_days = 1
      }
      delivery-errors = {
        prefix                                 = local.firehose_error_prefix
        expiration_days                        = 30
        abort_incomplete_multipart_upload_days = 1
      }
    },
  )

  tags = local.common_tags
}

resource "aws_glue_catalog_database" "telemetry" {
  name        = local.telemetry_database
  description = "Spanwake's stored telemetry: one table per signal over the Firehose Parquet in the telemetry bucket."
}

resource "aws_glue_catalog_table" "telemetry" {
  for_each = local.telemetry_signals

  name          = each.key
  database_name = aws_glue_catalog_database.telemetry.name
  description   = "Stored ${each.key}, partitioned by retention tier, tenant, signal, date and hour through partition projection."
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL                      = "TRUE"
    classification                = "parquet"
    "parquet.compression"         = "SNAPPY"
    "projection.enabled"          = "true"
    "projection.ret.type"         = "enum"
    "projection.ret.values"       = join(",", local.retention_tiers)
    "projection.tenant.type"      = "injected"
    "projection.signal.type"      = "enum"
    "projection.signal.values"    = each.key
    "projection.dt.type"          = "date"
    "projection.dt.format"        = "yyyy-MM-dd"
    "projection.dt.range"         = "2026-12-01,NOW"
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "projection.hour.type"        = "integer"
    "projection.hour.range"       = "0,23"
    "projection.hour.digits"      = "2"
    "storage.location.template"   = local.telemetry_location_template
  }

  dynamic "partition_keys" {
    for_each = local.telemetry_partition_keys

    content {
      name = partition_keys.value
      type = "string"
    }
  }

  storage_descriptor {
    location      = "s3://${local.telemetry_bucket_name}/"
    input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"

    ser_de_info {
      name                  = "parquet"
      serialization_library = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"

      parameters = {
        "serialization.format" = "1"
      }
    }

    dynamic "columns" {
      for_each = local.telemetry_columns

      content {
        name = columns.value.name
        type = columns.value.type
      }
    }
  }
}

resource "aws_athena_workgroup" "telemetry" {
  name          = "${local.prefix}-telemetry"
  description   = "Runs the query API's statements over the telemetry tables, with results kept for one day."
  force_destroy = var.environment != "production"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = false
    bytes_scanned_cutoff_per_query     = var.athena_bytes_scanned_cutoff_per_query

    result_configuration {
      output_location = "s3://${local.telemetry_bucket_name}/${local.athena_results_prefix}"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = module.tenant_foundation.pooled_key_arn
      }
    }
  }
}

variable "athena_bytes_scanned_cutoff_per_query" {
  description = "Bytes one Athena query may scan in the telemetry workgroup before Athena cancels it, capping the cost of a single query. Athena's minimum is 10 MB."
  type        = number
  default     = 10737418240

  validation {
    condition     = var.athena_bytes_scanned_cutoff_per_query >= 10485760
    error_message = "athena_bytes_scanned_cutoff_per_query must be at least 10485760 bytes, Athena's minimum."
  }
}

output "telemetry_bucket_name" {
  description = "The bucket holding stored telemetry as Parquet under ret=/tenant=/signal=/dt=/hour=, with Athena results under athena-results/."
  value       = module.telemetry_bucket.bucket
}

output "telemetry_glue_database" {
  description = "The Glue database holding the logs and spans tables."
  value       = aws_glue_catalog_database.telemetry.name
}

output "telemetry_athena_workgroup" {
  description = "The Athena workgroup the query API runs its statements in."
  value       = aws_athena_workgroup.telemetry.name
}
