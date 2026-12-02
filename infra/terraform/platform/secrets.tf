# secrets/local.env (git-ignored) is the single source of external
# credentials. Terraform parses it, adds the credentials it generates itself,
# and writes everything into one Kubernetes Secret, alc-secrets.
#
# Every value is sensitive: it never appears in plan output. The local state
# file does hold the values; it is git-ignored (*.tfstate*) and stays local.

locals {
  required_secret_keys = [
    "GRAPH_MAILBOX",
    "GRAPH_TENANT_ID",
    "GRAPH_CLIENT_ID",
    "GRAPH_CLIENT_SECRET",
    "SENDGRID_API_KEY",
    "MAIL_FROM",
    "MAIL_ALLOWLIST",
    "OPENAI_API_KEY",
    "OPENAI_ORG",
    "OPENAI_PROJECT",
    "OPENAI_MODEL",
    "SALESFORCE_CASE_ENABLED",
    "SALESFORCE_URL",
    "SALESFORCE_CLIENT_ID",
    "SALESFORCE_CLIENT_SECRET",
    "SNOWFLAKE_API_URL",
    "SNOWFLAKE_API_KEY",
    "ZENTEK_CONNECT_API_URL",
    "ZENTEK_CONNECT_API_USERNAME",
    "ZENTEK_CONNECT_API_PASSWORD",
  ]

  secrets_file = abspath("${path.module}/${var.secrets_file}")

  # KEY=VALUE lines; blank lines and # comments are skipped, an optional
  # "export " prefix and surrounding quotes are removed, empty values are kept.
  secret_lines = [
    for line in split("\n", replace(sensitive(file(local.secrets_file)), "\r", "")) :
    trimprefix(trimspace(line), "export ")
    if trimspace(line) != "" && !startswith(trimspace(line), "#") && strcontains(line, "=")
  ]

  file_secrets = {
    for line in local.secret_lines :
    trimspace(split("=", line)[0]) => trim(trimspace(join("=", slice(split("=", line), 1, length(split("=", line))))), "\"'")
  }

  file_secret_keys = nonsensitive(keys(local.file_secrets))

  generated_secrets = {
    SESSION_SECRET    = random_password.session_secret.result
    ADMIN_USERNAME    = "admin"
    ADMIN_PASSWORD    = random_password.admin.result
    POSTGRES_PASSWORD = random_password.postgres.result
  }

  all_secrets = merge(local.file_secrets, local.generated_secrets)

  # Rolls the pods when a secret value changes. A digest of all values
  # together (including high-entropy generated ones) reveals nothing.
  secrets_checksum = nonsensitive(sha256(jsonencode(local.all_secrets)))
}

resource "random_password" "session_secret" {
  length  = 64
  special = false
}

resource "random_password" "admin" {
  length  = 24
  special = false
}

# Alphanumeric so it can be embedded in DATABASE_URL without URL-encoding.
resource "random_password" "postgres" {
  length  = 32
  special = false
}

resource "kubernetes_secret_v1" "alc" {
  metadata {
    name      = "alc-secrets"
    namespace = kubernetes_namespace_v1.alc.metadata[0].name
    labels = {
      "app.kubernetes.io/part-of"    = "alc"
      "app.kubernetes.io/managed-by" = "terraform"
    }
  }

  type = "Opaque"
  data = local.all_secrets

  lifecycle {
    precondition {
      condition     = length(setsubtract(local.required_secret_keys, local.file_secret_keys)) == 0
      error_message = "secrets/local.env is missing keys: ${join(", ", setsubtract(local.required_secret_keys, local.file_secret_keys))}. See infra/local.env.example."
    }
  }
}
