variable "project" {
  description = "Name prefix for every resource and SSM parameter."
  type        = string
  default     = "virtual-binder"
}

variable "stage" {
  description = "Deployment stage. SST reads this stage's parameters from /<project>/<stage>/."
  type        = string
  default     = "prod"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "aws_profile" {
  description = "AWS CLI profile to deploy with."
  type        = string
  default     = "dlang-sandbox"
}

variable "domain_name" {
  description = "Apex domain served by CloudFront. Its Route 53 hosted zone is created here."
  type        = string
  default     = "myvirtualbinder.com"
}

variable "admin_email" {
  description = "Email of the first ADMIN user. Cognito emails a temporary password. Leave empty to create no user. Set it in terraform.tfvars (gitignored), never in code."
  type        = string
  default     = ""

  validation {
    condition     = var.admin_email == "" || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.admin_email))
    error_message = "admin_email must be an email address or empty."
  }
}

variable "refresh_token_days" {
  description = "How long a sign-in lasts before the password is asked for again."
  type        = number
  default     = 30
}

variable "upload_retention_days" {
  description = "Days to keep each raw uploaded CSV (the parsed collection is kept separately)."
  type        = number
  default     = 30
}

variable "deletion_protection" {
  description = "Protect the user pool and the app table from deletion."
  type        = bool
  default     = true
}
