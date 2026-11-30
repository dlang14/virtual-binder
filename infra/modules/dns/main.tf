# The domain stays registered at GoDaddy; GoDaddy delegates to these nameservers so SST can manage
# the CloudFront records and ACM validation in this zone.
resource "aws_route53_zone" "this" {
  name    = var.domain_name
  comment = "Virtual Binder (registered at GoDaddy, delegated here)"
}

resource "aws_ssm_parameter" "zone_id" {
  name  = "${var.ssm_prefix}/hosted_zone_id"
  type  = "String"
  value = aws_route53_zone.this.zone_id
}

resource "aws_ssm_parameter" "domain_name" {
  name  = "${var.ssm_prefix}/domain_name"
  type  = "String"
  value = var.domain_name
}
