variable "cluster_name" {
  description = "Name of the k3d cluster; must match metadata.name in infra/k3d/alc.yaml."
  type        = string
  default     = "alc"
}
