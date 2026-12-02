output "kube_context" {
  description = "kubeconfig context of the cluster, used by the platform stage."
  value       = "k3d-${var.cluster_name}"
  depends_on  = [terraform_data.ensure_running]
}
