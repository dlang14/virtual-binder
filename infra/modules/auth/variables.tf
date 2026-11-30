variable "name" {
  type = string
}

variable "ssm_prefix" {
  type = string
}

variable "site_url" {
  description = "Linked from the invite email."
  type        = string
}

variable "admin_email" {
  type = string
}

variable "refresh_token_days" {
  type = number
}

variable "deletion_protection" {
  type = bool
}
