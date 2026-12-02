variable "kubeconfig_path" {
  description = "kubeconfig that holds the k3d context (k3d merges into the default one)."
  type        = string
  default     = "~/.kube/config"
}

variable "kube_context" {
  description = "kubeconfig context of the k3d cluster."
  type        = string
  default     = "k3d-alc"
}

variable "namespace" {
  description = "Namespace for NATS, PostgreSQL and the ALC services."
  type        = string
  default     = "alc"
}

variable "secrets_file" {
  description = "Git-ignored KEY=VALUE file that is the single source of external credentials."
  type        = string
  default     = "../../../secrets/local.env"
}

variable "image_id" {
  description = "Docker image ID of alc:dev. A new ID rolls every ALC Deployment."
  type        = string
  default     = ""
}
