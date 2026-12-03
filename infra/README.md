# ALC infrastructure

All of ALC's infrastructure is declared here, in Terraform and Helm. `make up` builds it on a local k3d cluster from nothing, and `make down` removes it.

## What runs where

```
host :8080 ──> k3d load balancer :80 ──> traefik (kube-system) ──> alc-web Service :80 ──> alc-web pods :8000

k3d cluster "alc" (1 server, 2 agents, rancher/k3s v1.36.4-k3s1)
├── namespace alc
│   ├── alc-web        Deployment, 2..5 pods (HPA on CPU), PDB minAvailable 1
│   ├── alc-poller     Deployment, exactly 1 pod, Recreate
│   ├── alc-worker     Deployment, 2..6 pods (KEDA ScaledObject; floor worker.minReplicas, 0 in the demo)
│   ├── alc-scheduler  Deployment, 1 pod, Recreate
│   ├── alc-migrate    Job, Helm pre-install/pre-upgrade hook
│   ├── alc-postgres   StatefulSet, 1 pod, pgvector/pgvector:0.8.7-pg17, PVC
│   ├── nats           StatefulSet, 1 pod, nats:2.15.3-alpine, JetStream file store on a PVC
│   └── alc-secrets    Secret (from Terraform)
└── namespace keda     KEDA 2.21.1 (operator, metrics API server, admission webhooks)
```

All ALC services use the one image `alc:dev`, built from the repository's `Dockerfile` and imported into the cluster (`imagePullPolicy: IfNotPresent`).

## Layout

| Path | What it holds |
|---|---|
| `k3d/alc.yaml` | Cluster shape: node counts, k3s image, port 8080 to the load balancer |
| `terraform/cluster/` | Stage 1. Creates and deletes the k3d cluster with the k3d CLI (`terraform_data` + `local-exec`) |
| `terraform/platform/` | Stage 2. Namespace, `alc-secrets`, NATS, KEDA, and two releases of `helm/alc` |
| `helm/alc/` | App chart: the four Deployments, the migration Job, PostgreSQL, RBAC, NetworkPolicies, HPA, PDB, ScaledObject |
| `local.env.example` | The keys `secrets/local.env` must contain |

The two Terraform stages are separate because the `helm` and `kubernetes` providers can only be configured once the cluster exists. The Makefile applies them in order.

The app chart is installed twice. The `alc-postgres` release renders only PostgreSQL, and the `alc` release renders only the services. A Helm pre-install hook runs before its own release's resources exist, so PostgreSQL goes into the earlier release. That way the migration Job finds a running database on the very first install.

## Scaling

- **alc-worker** is scaled by KEDA's `nats-jetstream` scaler. It reads the lag (pending plus unacknowledged, `lagStrategy: all`) of consumer `worker` on stream `ALC` from the NATS monitoring endpoint (`nats.alc.svc.cluster.local:8222/jsz`) every `worker.scaling.pollingInterval` (10 s). The floor is `worker.minReplicas` in `helm/alc/values.yaml`, 2 by default (the owner's choice), so two workers are always running. Above that the count grows by one replica per 5 pending (`worker.scaling.lagThreshold`), up to `worker.maxReplicas` (6). Workers above the floor go after the HPA's scale-down window (`worker.scaling.scaleDownStabilizationSeconds`, 300 s, the HPA default); with a floor of 0 the last one goes after `worker.scaling.cooldownPeriod` (120 s) with nothing pending. Scale-to-zero wakes a worker on the first pending message (`activationLagThreshold: 0`), and the Architecture page shows the Worker as "Scaled to zero" while it is idle. The stream and consumer are created by the application, and until they exist the ScaledObject reports not Ready.
- **Background jobs.** A second trigger reads consumer `jobs` (`worker.scaling.jobsConsumer`, subjects `alc.job.>`): Feedback Case pseudonymisation and Benchmark runs. One replica per waiting or running job (`worker.scaling.jobsLagThreshold`, 1) and activation at any lag, so a queued job wakes a worker from a floor of 0. A job's message stays unacknowledged with progress heartbeats while it runs, so KEDA keeps that worker until the job is done; a worker stopped mid-job naks the message and another takes it over. The `jobs` consumer is created by every queue client (web, poller, worker, scheduler). A Benchmark run replays at most two cases at once with a pause after each, so the worker running it keeps handling mail.
- **Scale-down is graceful.** On SIGTERM a worker reports "Stopping", lets the message in hand finish for up to 25 s (`alc.queue.SHUTDOWN_GRACE_SECONDS`), otherwise cancels it, gives its claim back and naks the message so another worker takes it within a second; then it reports "Stopped" and exits. `worker.terminationGracePeriodSeconds` (60 s) leaves room for that. A worker killed outright loses nothing either: the message is redelivered after `ack_wait` and the scheduler's sweep republishes the mail. No PodDisruptionBudget selects the workers, so nothing holds a scale-down back.
- **Demo values.** `helm/alc/values.demo.yaml` sets the floor to 0, `cooldownPeriod` to 60 s and the scale-down window to 30 s, so a burst shows scale-from-zero and scale-to-zero within a few minutes. `make demo-scaling` applies it (Terraform variable `worker_demo_scaling`), `make default-scaling` goes back; `make up`/`make image` use the defaults unless `WORKER_DEMO_SCALING=true` is given.
- **The scaling proof.** `make scaling-proof` (`scripts/scaling-proof.sh`) checks its preconditions, sends a burst of test mail through the scheduler pod (`python -m alc.devtools burst`), samples the Deployment, the HPA and the consumer every 5 s until the queue is empty and the workers are back at the floor, and writes a Markdown report to `scaling-proof/` (git-ignored). It applies nothing unless given `--apply-demo-values`. Burst mail is categorised by a stand-in, not the language model, and never starts a Conversation; remove it with "Remove burst mail" on the Architecture page or `python -m alc.devtools remove`.
- **alc-web** is scaled by an HPA on CPU (target 70 %), from 2 to 5 pods. k3s ships metrics-server.
- **alc-poller** and **alc-scheduler** are singletons. `Recreate` makes sure two never run at the same time.

## Secrets

1. `secrets/local.env` (git-ignored, `KEY=VALUE` lines) is the only source of external credentials. `local.env.example` lists the required keys. Empty values are allowed.
2. Terraform reads it, adds `SESSION_SECRET`, `ADMIN_USERNAME=admin`, `ADMIN_PASSWORD` and `POSTGRES_PASSWORD` (generated by the `random` provider and kept in state), and writes one Secret, `alc-secrets`. Plan output shows every value as `(sensitive value)`.
3. Each ALC component receives only the keys it needs, by name (web: session secret and the optional `SKILL_API_TOKEN` of the improvement skill's internal API; poller: mailbox credentials and `MAIL_FROM` for loop prevention; worker: model credentials, SendGrid key with `MAIL_FROM`, `MAIL_ALLOWLIST` and the mailbox as Reply-To, order-history and Zentek Connect read credentials; scheduler: order-history credentials for the Location directory refresh, the SendGrid keys for Reminders and the Salesforce credentials with the Case switch; migration: admin account). `DATABASE_URL` is assembled in the pod spec from `$(POSTGRES_PASSWORD)`, so the password never appears in a manifest. The PostgreSQL pod only receives `POSTGRES_PASSWORD`.
4. Terraform state holds the values. It is local and git-ignored (`*.tfstate*`, `.terraform/`). `make down` deletes the platform state together with the cluster.
5. A changed secret value changes a checksum annotation, and that rolls the pods.

## Security

- `alc-web` runs as ServiceAccount `alc-web`, whose Role allows only `get` on the four named ALC Deployments in `alc`. The other ALC pods use `alc-app`, which has no permissions and no mounted token. The migration hook uses the namespace default account without a token.
- Every ALC pod runs as UID/GID 10001, non-root, with a read-only root filesystem (writable `emptyDir` at `/tmp`), all capabilities dropped, no privilege escalation, seccomp `RuntimeDefault`, and resource requests and limits. PostgreSQL gets the same hardening as UID 999.
- NetworkPolicies, enforced by k3s's embedded controller, deny all ingress and egress in `alc` by default. The only allowed traffic is:
  - DNS, to kube-dns
  - ALC services to PostgreSQL :5432, and all but the migration job to NATS :4222 (the migration never uses the queue)
  - poller, worker and scheduler out on TCP 443 to addresses outside the cluster networks, for external APIs over TLS (web and the migration job get no external egress; Knowledge Entries saved in the web are embedded by the worker, so the web needs neither the OpenAI key nor egress)
  - traefik to web :8000
  - web to the Kubernetes API (:6443)
  - the `keda` namespace to NATS monitoring :8222

## Commands

| Command | Effect |
|---|---|
| `make up` | Cluster, then image build and import, then platform and app. Idempotent; it also recreates a cluster that was deleted outside Terraform |
| `make image` | Rebuild `alc:dev`, import it, and roll the Deployments (the image ID is a pod annotation) |
| `make status` | Pods, ScaledObject, HPA, Deployments |
| `make logs-<service>` | Follow logs of `web`, `poller`, `worker`, `scheduler`, `migrate` or `postgres` |
| `make admin-password` | Print the generated UI admin password (user `admin`) |
| `make demo-scaling` / `make default-scaling` | Layer `values.demo.yaml` over the app release (floor 0, quick scale-down), or go back to the defaults |
| `make scaling-proof` | Burst of test mail, timeline and report (`ARGS="--count 100 --apply-demo-values"`) |
| `make skill-env` | Print `export ALC_URL=…` and `export SKILL_API_TOKEN=…` for the improvement skill (`eval "$(make skill-env)"`); fails when the token is empty |
| `make down` | Delete the cluster and everything in it |

Requirements: docker, k3d, helm, terraform, kubectl. The UI is at http://localhost:8080.

The developer tools (`config.devToolsEnabled`, env `DEV_TOOLS_ENABLED`) are off in the chart's defaults and in the application. The local cluster switches it on in `infra/helm/alc/values.local.yaml`, which the platform stage passes to the app release before its own values; any other deployment leaves that file out. "Simulate Sender reply" on the Conversation page only adds a synthetic, marked Inbound Mail to a Conversation; "Send a burst of test mail" on the Architecture page (and `python -m alc.devtools`) adds synthetic burst mail categorised by a stand-in, never by the language model. Neither sends anything.

"Skip time" (+1/+3/+7 days) on the Conversation page follows the same switch. It moves one Conversation's waiting clock into the past (the change is audited and the moved period is marked simulated); the scheduler's next timer pass then sends the reminder (a real, allowlist-redirected Agent Reply) or stalls the Order Draft and asks for its Salesforce Case, which is only sent while `SALESFORCE_CASE_ENABLED` is true, and only to a sandbox org. The local cluster keeps that switch off, so a Case is recorded as Stubbed.
