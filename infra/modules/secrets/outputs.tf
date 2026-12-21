output "justtcg_arn" {
  value = aws_secretsmanager_secret.justtcg.arn
}

output "justtcg_backup_arn" {
  value = aws_secretsmanager_secret.justtcg_backup.arn
}

output "pkmnprices_arn" {
  value = aws_secretsmanager_secret.pkmnprices.arn
}
