# Stage 1: the local k3d cluster.
#
# k3d is driven through its CLI (terraform_data + local-exec) instead of a
# community provider. The cluster's shape lives in infra/k3d/alc.yaml.

locals {
  config_file = abspath("${path.module}/../../k3d/alc.yaml")
}

# Owns the cluster: created once, deleted on destroy, replaced when the k3d
# config changes.
resource "terraform_data" "cluster" {
  input = {
    name   = var.cluster_name
    config = local.config_file
  }

  triggers_replace = [filesha256(local.config_file)]

  provisioner "local-exec" {
    command = "k3d cluster get ${self.input.name} >/dev/null 2>&1 || k3d cluster create --config ${self.input.config}"
  }

  provisioner "local-exec" {
    when    = destroy
    command = "k3d cluster delete ${self.input.name}"
  }
}

# Runs on every apply: recreates the cluster if it was deleted outside
# Terraform, starts it if it was stopped, and refreshes the kubeconfig entry.
resource "terraform_data" "ensure_running" {
  triggers_replace = [timestamp()]

  provisioner "local-exec" {
    command = <<-EOT
      set -e
      k3d cluster get ${var.cluster_name} >/dev/null 2>&1 || k3d cluster create --config ${local.config_file}
      k3d cluster start ${var.cluster_name} --wait >/dev/null
      k3d kubeconfig merge ${var.cluster_name} --kubeconfig-merge-default --kubeconfig-switch-context=false >/dev/null
    EOT
  }

  depends_on = [terraform_data.cluster]
}
