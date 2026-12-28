locals {
  ses_feedback_event_types = {
    BOUNCE         = "Bounce"
    COMPLAINT      = "Complaint"
    DELIVERY_DELAY = "DeliveryDelay"
    REJECT         = "Reject"
  }

  ses_reputation_alarms = {
    bounce = {
      metric_name = "Reputation.BounceRate"
      threshold   = 0.02
      description = "Spanwake's SES bounce rate has reached 2%. AWS reviews the account at 5% and can pause its email."
    }
    complaint = {
      metric_name = "Reputation.ComplaintRate"
      threshold   = 0.0005
      description = "Spanwake's SES complaint rate has reached 0.05%. AWS reviews the account at 0.1% and can pause its email."
    }
  }
}

resource "aws_sesv2_configuration_set_event_destination" "ses_events" {
  configuration_set_name = module.ses.configuration_set_name
  event_destination_name = "eventbridge-feedback"

  event_destination {
    enabled              = true
    matching_event_types = sort(keys(local.ses_feedback_event_types))

    event_bridge_destination {
      event_bus_arn = "arn:aws:events:${var.aws_region}:${data.aws_caller_identity.current.account_id}:event-bus/default"
    }
  }

  depends_on = [aws_cloudwatch_event_target.ses_events]
}

resource "aws_cloudwatch_event_rule" "ses_events" {
  name        = "${local.prefix}-ses-events"
  description = "Bounce, complaint, delivery delay and reject events for mail sent through the transactional configuration set"

  event_pattern = jsonencode({
    source = ["aws.ses"]
    detail = {
      eventType = sort(values(local.ses_feedback_event_types))
      mail = {
        tags = { "ses:configuration-set" = [module.ses.configuration_set_name] }
      }
    }
  })

  tags = { Name = "${local.prefix}-ses-events" }
}

resource "aws_cloudwatch_event_target" "ses_events" {
  rule = aws_cloudwatch_event_rule.ses_events.name
  arn  = aws_cloudwatch_log_group.ses_events.arn

  input_transformer {
    input_paths = {
      time    = "$.time"
      type    = "$.detail.eventType"
      message = "$.detail.mail.messageId"
    }
    input_template = "{\"timestamp\": \"<time>\", \"message\": \"<type> <message>\"}"
  }

  depends_on = [aws_cloudwatch_log_resource_policy.ses_events]
}

resource "aws_cloudwatch_log_group" "ses_events" {
  name              = "/aws/events/${local.prefix}-ses-events"
  retention_in_days = 30

  tags = { Name = "${local.prefix}-ses-events" }
}

resource "aws_cloudwatch_log_resource_policy" "ses_events" {
  policy_name = "${local.prefix}-ses-events"

  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowEventBridgeCreateStream"
        Effect    = "Allow"
        Principal = { Service = ["events.amazonaws.com", "delivery.logs.amazonaws.com"] }
        Action    = "logs:CreateLogStream"
        Resource  = "${aws_cloudwatch_log_group.ses_events.arn}:*"
      },
      {
        Sid       = "AllowEventBridgePutEvents"
        Effect    = "Allow"
        Principal = { Service = ["events.amazonaws.com", "delivery.logs.amazonaws.com"] }
        Action    = "logs:PutLogEvents"
        Resource  = "${aws_cloudwatch_log_group.ses_events.arn}:*:*"
        Condition = { ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.ses_events.arn } }
      },
    ]
  })
}

resource "aws_cloudwatch_metric_alarm" "ses_reputation" {
  for_each = local.ses_reputation_alarms

  alarm_name        = "${local.prefix}-ses-${each.key}-rate"
  alarm_description = each.value.description

  namespace           = "AWS/SES"
  metric_name         = each.value.metric_name
  statistic           = "Maximum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = each.value.threshold
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = [module.alarms.sns_topic_arn]
  ok_actions    = [module.alarms.sns_topic_arn]

  tags = { Name = "${local.prefix}-ses-${each.key}-rate" }
}
