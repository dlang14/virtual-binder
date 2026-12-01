resource "aws_cognito_user_pool" "this" {
  name                     = var.name
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  mfa_configuration        = "OFF"
  deletion_protection      = var.deletion_protection ? "ACTIVE" : "INACTIVE"

  # Invite-only: users are created by an admin and get a temporary password by email.
  admin_create_user_config {
    allow_admin_create_user_only = true

    invite_message_template {
      email_subject = "Your Virtual Binder invite"
      email_message = "You're invited to Virtual Binder: ${var.site_url}<br><br>Sign in with {username} and the temporary password {####}. You'll choose your own password the first time you sign in."
      sms_message   = "Virtual Binder: sign in with {username} and temporary password {####}"
    }
  }

  password_policy {
    minimum_length                   = 12
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = false
    temporary_password_validity_days = 7
  }

  # The app has no forgot-password flow; an admin resets passwords.
  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }

  email_configuration {
    email_sending_account = "COGNITO_DEFAULT"
  }
}

# Public client for the browser: no secret, direct username + password sign-in (no Hosted UI).
resource "aws_cognito_user_pool_client" "web" {
  name         = "${var.name}-web"
  user_pool_id = aws_cognito_user_pool.this.id

  generate_secret               = false
  explicit_auth_flows           = ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true
  auth_session_validity         = 10

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = var.refresh_token_days

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  read_attributes  = ["email", "email_verified"]
  write_attributes = []
}

resource "aws_cognito_user_group" "admin" {
  name         = "ADMIN"
  user_pool_id = aws_cognito_user_pool.this.id
  description  = "Admin page, no refresh limit"
  precedence   = 1
}

resource "aws_cognito_user_group" "user" {
  name         = "USER"
  user_pool_id = aws_cognito_user_pool.this.id
  description  = "Regular users, daily refresh limit"
  precedence   = 10
}

resource "aws_cognito_user" "admin" {
  count = var.admin_email == "" ? 0 : 1

  user_pool_id             = aws_cognito_user_pool.this.id
  username                 = var.admin_email
  desired_delivery_mediums = ["EMAIL"]

  attributes = {
    email          = var.admin_email
    email_verified = "true"
  }
}

resource "aws_cognito_user_in_group" "admin" {
  count = var.admin_email == "" ? 0 : 1

  user_pool_id = aws_cognito_user_pool.this.id
  group_name   = aws_cognito_user_group.admin.name
  username     = aws_cognito_user.admin[0].username
}

resource "aws_ssm_parameter" "user_pool_id" {
  name  = "${var.ssm_prefix}/user_pool_id"
  type  = "String"
  value = aws_cognito_user_pool.this.id
}

resource "aws_ssm_parameter" "user_pool_arn" {
  name  = "${var.ssm_prefix}/user_pool_arn"
  type  = "String"
  value = aws_cognito_user_pool.this.arn
}

resource "aws_ssm_parameter" "client_id" {
  name  = "${var.ssm_prefix}/user_pool_client_id"
  type  = "String"
  value = aws_cognito_user_pool_client.web.id
}
