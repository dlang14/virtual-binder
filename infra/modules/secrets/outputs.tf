output "justtcg_arn" {
  value = aws_secretsmanager_secret.justtcg.arn
}

output "pkmnprices_arn" {
  value = aws_secretsmanager_secret.pkmnprices.arn
}
