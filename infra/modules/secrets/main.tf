# Empty secrets: OpenTofu never holds the key values. Set them once after apply (docs/hosting.md):
#   aws secretsmanager put-secret-value --secret-id <arn> --secret-string '<key>'
resource "aws_secretsmanager_secret" "justtcg" {
  name                    = "${var.project}/${var.stage}/justtcg-api-key"
  description             = "JustTCG API key shared by every user's price lookups (server-side only)"
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret" "pkmnprices" {
  name                    = "${var.project}/${var.stage}/pkmnprices-api-key"
  description             = "PkmnPrices API key for TCGplayer id lookups (server-side only)"
  recovery_window_in_days = 7
}

resource "aws_ssm_parameter" "justtcg_arn" {
  name  = "${var.ssm_prefix}/justtcg_secret_arn"
  type  = "String"
  value = aws_secretsmanager_secret.justtcg.arn
}

resource "aws_ssm_parameter" "pkmnprices_arn" {
  name  = "${var.ssm_prefix}/pkmnprices_secret_arn"
  type  = "String"
  value = aws_secretsmanager_secret.pkmnprices.arn
}
