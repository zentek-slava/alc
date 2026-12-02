# Stage 2 talks to the cluster created by stage 1 through its kubeconfig
# context. Keeping the stages separate means these providers are configured
# only once the cluster exists, on a fresh machine and on re-apply alike.

provider "kubernetes" {
  config_path    = pathexpand(var.kubeconfig_path)
  config_context = var.kube_context
}

provider "helm" {
  kubernetes = {
    config_path    = pathexpand(var.kubeconfig_path)
    config_context = var.kube_context
  }
}
