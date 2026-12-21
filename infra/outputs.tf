output "name_servers" {
  description = "Set these four as custom nameservers for the domain at GoDaddy."
  value       = module.dns.name_servers
}

output "hosted_zone_id" {
  value = module.dns.zone_id
}

output "user_pool_id" {
  value = module.auth.user_pool_id
}

output "user_pool_client_id" {
  value = module.auth.client_id
}

output "table_name" {
  value = module.data.table_name
}

output "bucket_name" {
  value = module.storage.bucket_name
}

output "justtcg_secret_arn" {
  value = module.secrets.justtcg_arn
}

output "justtcg_backup_secret_arn" {
  value = module.secrets.justtcg_backup_arn
}

output "pkmnprices_secret_arn" {
  value = module.secrets.pkmnprices_arn
}

output "ssm_prefix" {
  description = "SST reads every value above from SSM under this prefix."
  value       = local.ssm_prefix
}
