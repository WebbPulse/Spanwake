locals {
  firehose_stream_prefix = local.prefix

  firehose_partition_query = "{ret: .partition.ret, tenant: .partition.tenant, signal: .partition.signal, dt: .partition.dt, hour: .partition.hour}"

  firehose_partition_prefix = "ret=!{partitionKeyFromQuery:ret}/tenant=!{partitionKeyFromQuery:tenant}/signal=!{partitionKeyFromQuery:signal}/dt=!{partitionKeyFromQuery:dt}/hour=!{partitionKeyFromQuery:hour}/"

  firehose_stream_arns = [for signal in local.telemetry_signals : "arn:aws:firehose:${var.aws_region}:${data.aws_caller_identity.current.account_id}:deliverystream/${local.firehose_stream_prefix}-${signal}"]

  api_ingest_policy_statements = [
    {
      Sid      = "IngestStreams"
      Effect   = "Allow"
      Action   = ["firehose:PutRecordBatch"]
      Resource = local.firehose_stream_arns
    },
  ]
}

resource "aws_cloudwatch_log_group" "firehose" {
  name              = "/aws/kinesisfirehose/${local.firehose_stream_prefix}"
  retention_in_days = 7
}

resource "aws_cloudwatch_log_stream" "firehose_delivery" {
  for_each = local.telemetry_signals

  name           = "${each.key}-delivery"
  log_group_name = aws_cloudwatch_log_group.firehose.name
}

data "aws_iam_policy_document" "firehose_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["firehose.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "firehose_delivery" {
  name               = "${local.prefix}-firehose-delivery"
  description        = "Assumed by the logs and spans Firehose streams to convert rows to Parquet and write them to the telemetry bucket"
  assume_role_policy = data.aws_iam_policy_document.firehose_assume.json
}

resource "aws_iam_role_policy" "firehose_delivery" {
  name = "firehose-delivery"
  role = aws_iam_role.firehose_delivery.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "TelemetryBucket"
        Effect   = "Allow"
        Action   = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
        Resource = [module.telemetry_bucket.bucket_arn]
      },
      {
        Sid    = "TelemetryObjects"
        Effect = "Allow"
        Action = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
        Resource = concat(
          local.telemetry_data_object_arns,
          ["${module.telemetry_bucket.bucket_arn}/${local.firehose_error_prefix}*"],
        )
      },
      {
        Sid      = "TelemetrySchema"
        Effect   = "Allow"
        Action   = ["glue:GetTable", "glue:GetTableVersion", "glue:GetTableVersions"]
        Resource = local.telemetry_glue_catalog_arns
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
      {
        Sid      = "DeliveryErrors"
        Effect   = "Allow"
        Action   = ["logs:PutLogEvents"]
        Resource = [for stream in aws_cloudwatch_log_stream.firehose_delivery : stream.arn]
      },
    ]
  })
}

resource "aws_kinesis_firehose_delivery_stream" "telemetry" {
  for_each = local.telemetry_signals

  name        = "${local.firehose_stream_prefix}-${each.key}"
  destination = "extended_s3"

  server_side_encryption {
    enabled  = true
    key_type = "AWS_OWNED_CMK"
  }

  extended_s3_configuration {
    role_arn    = aws_iam_role.firehose_delivery.arn
    bucket_arn  = module.telemetry_bucket.bucket_arn
    kms_key_arn = module.tenant_foundation.pooled_key_arn

    prefix              = local.firehose_partition_prefix
    error_output_prefix = "${local.firehose_error_prefix}${each.key}/!{firehose:error-output-type}/dt=!{timestamp:yyyy-MM-dd}/"
    file_extension      = ".parquet"

    buffering_size     = 64
    buffering_interval = var.firehose_buffering_seconds

    dynamic_partitioning_configuration {
      enabled = true
    }

    processing_configuration {
      enabled = true

      processors {
        type = "RecordDeAggregation"

        parameters {
          parameter_name  = "SubRecordType"
          parameter_value = "DELIMITED"
        }

        parameters {
          parameter_name  = "Delimiter"
          parameter_value = base64encode("\n")
        }
      }

      processors {
        type = "MetadataExtraction"

        parameters {
          parameter_name  = "JsonParsingEngine"
          parameter_value = "JQ-1.6"
        }

        parameters {
          parameter_name  = "MetadataExtractionQuery"
          parameter_value = local.firehose_partition_query
        }
      }
    }

    data_format_conversion_configuration {
      enabled = true

      input_format_configuration {
        deserializer {
          open_x_json_ser_de {
            case_insensitive = false
          }
        }
      }

      output_format_configuration {
        serializer {
          parquet_ser_de {
            compression = "SNAPPY"
          }
        }
      }

      schema_configuration {
        database_name = aws_glue_catalog_database.telemetry.name
        table_name    = aws_glue_catalog_table.telemetry[each.key].name
        role_arn      = aws_iam_role.firehose_delivery.arn
        region        = var.aws_region
        version_id    = "LATEST"
      }
    }

    cloudwatch_logging_options {
      enabled         = true
      log_group_name  = aws_cloudwatch_log_group.firehose.name
      log_stream_name = aws_cloudwatch_log_stream.firehose_delivery[each.key].name
    }
  }

  depends_on = [aws_iam_role_policy.firehose_delivery]
}

output "ingest_firehose_stream_prefix" {
  description = "The prefix of the logs and spans Firehose streams, `<prefix>-logs` and `<prefix>-spans`, which the API reads from INGEST_FIREHOSE_STREAM_PREFIX."
  value       = local.firehose_stream_prefix
}
