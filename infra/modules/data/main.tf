# One table for everything per user (profile, build state, daily limit counters, custom binders).
# Keys: PK = USER#<cognito sub>, SK = PROFILE | BUILD | BINDERS | LIMIT#<kind>#<yyyy-mm-dd>.
resource "aws_dynamodb_table" "app" {
  name                        = "${var.name}-app"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "PK"
  range_key                   = "SK"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  # Limit counters expire on their own.
  ttl {
    attribute_name = "expiresAt"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_ssm_parameter" "table_name" {
  name  = "${var.ssm_prefix}/table_name"
  type  = "String"
  value = aws_dynamodb_table.app.name
}

resource "aws_ssm_parameter" "table_arn" {
  name  = "${var.ssm_prefix}/table_arn"
  type  = "String"
  value = aws_dynamodb_table.app.arn
}
