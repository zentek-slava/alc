# Stage 2: everything that runs inside the cluster.
#
#   namespace alc   NATS (JetStream), PostgreSQL, the ALC services
#   namespace keda  KEDA (scales alc-worker on JetStream consumer lag)

locals {
  chart_dir = abspath("${path.module}/../../helm/alc")

  # Local charts carry no version bump, so a digest of the chart files makes
  # Terraform upgrade the releases whenever a template or default changes.
  chart_checksum = sha256(join("", [
    for f in sort(fileset(local.chart_dir, "**")) : filesha256("${local.chart_dir}/${f}")
  ]))
}

# The API server as pods reach it once the kubernetes Service is translated: the
# server node's address and port. alc-web's NetworkPolicy allows exactly this.
data "kubernetes_endpoint_slice_v1" "kube_api" {
  metadata {
    name      = "kubernetes"
    namespace = "default"
  }
}

locals {
  kube_api_cidrs = sort(distinct(flatten([
    for e in data.kubernetes_endpoint_slice_v1.kube_api.endpoint : [for a in e.addresses : "${a}/32"]
  ])))
  kube_api_port = data.kubernetes_endpoint_slice_v1.kube_api.port[0].port
}

resource "kubernetes_namespace_v1" "alc" {
  metadata {
    name = var.namespace
    labels = {
      "app.kubernetes.io/part-of" = "alc"
    }
  }
}

resource "helm_release" "nats" {
  name       = "nats"
  namespace  = kubernetes_namespace_v1.alc.metadata[0].name
  repository = "https://nats-io.github.io/k8s/helm/charts/"
  chart      = "nats"
  version    = "2.15.3"
  values     = [file("${path.module}/values/nats.yaml")]
  wait       = true
  timeout    = 600
}

resource "helm_release" "keda" {
  name             = "keda"
  namespace        = "keda"
  create_namespace = true
  repository       = "https://kedacore.github.io/charts"
  chart            = "keda"
  version          = "2.21.1"
  values           = [file("${path.module}/values/keda.yaml")]
  wait             = true
  timeout          = 600
}

# PostgreSQL is a separate release of the same chart, installed first, so the
# app release's pre-install migration hook finds a running database. (A hook
# runs before the release's own resources exist.)
resource "helm_release" "postgres" {
  name      = "alc-postgres"
  namespace = kubernetes_namespace_v1.alc.metadata[0].name
  chart     = local.chart_dir
  wait      = true
  timeout   = 600

  values = [yamlencode({
    components      = { postgres = true, app = false }
    chartChecksum   = local.chart_checksum
    secretsChecksum = local.secrets_checksum
  })]

  depends_on = [kubernetes_secret_v1.alc]
}

resource "helm_release" "app" {
  name      = "alc"
  namespace = kubernetes_namespace_v1.alc.metadata[0].name
  chart     = local.chart_dir
  wait      = true
  timeout   = 600

  # values.local.yaml holds the local cluster's switches (dev tools on); the chart's
  # own defaults keep them off. The demo overlay (scale-to-zero, quick scale-down) comes
  # last so it wins; see `make demo-scaling` and infra/helm/alc/values.demo.yaml.
  values = concat([file("${local.chart_dir}/values.local.yaml"), yamlencode({
    components = { postgres = false, app = true }
    image      = { id = var.image_id }
    nats = {
      serviceName = helm_release.nats.name
    }
    keda = {
      namespace = helm_release.keda.namespace
    }
    networkPolicy = {
      kubeApi = { cidrs = local.kube_api_cidrs, port = local.kube_api_port }
    }
    chartChecksum   = local.chart_checksum
    secretsChecksum = local.secrets_checksum
  })], var.worker_demo_scaling ? [file("${local.chart_dir}/values.demo.yaml")] : [])

  depends_on = [
    kubernetes_secret_v1.alc,
    helm_release.nats,
    helm_release.keda,
    helm_release.postgres,
  ]
}
