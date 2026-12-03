# Local ALC environment on k3d. See infra/README.md.

SHELL        := /bin/bash
.SHELLFLAGS  := -eu -o pipefail -c

CLUSTER      := alc
CONTEXT      := k3d-$(CLUSTER)
NAMESPACE    := alc
IMAGE        := alc:dev
SECRETS_FILE := secrets/local.env
TF_CLUSTER   := infra/terraform/cluster
TF_PLATFORM  := infra/terraform/platform
KUBECTL      := kubectl --context $(CONTEXT) -n $(NAMESPACE)
TF_FLAGS     := -input=false -auto-approve
# true layers infra/helm/alc/values.demo.yaml (scale-to-zero) over the app release.
WORKER_DEMO_SCALING ?= false

SERVICES     := web poller worker scheduler migrate postgres

.PHONY: help up down cluster image image-build platform status admin-password skill-env check-secrets check-image \
        demo-scaling default-scaling scaling-proof $(addprefix logs-,$(SERVICES))

help:
	@echo "make up              create cluster, build+import image, install platform and app (idempotent)"
	@echo "make down            delete the cluster and everything in it"
	@echo "make image           rebuild alc:dev, import it into the cluster, roll the Deployments"
	@echo "make status          pods, ScaledObject, HPA"
	@echo "make logs-<service>  follow logs of: $(SERVICES)"
	@echo "make admin-password  print the generated UI admin password"
	@echo "make demo-scaling    workers scale to zero and back within minutes (values.demo.yaml)"
	@echo "make default-scaling back to the default floor of 2 workers"
	@echo "make scaling-proof   burst of test mail, timeline and report (scripts/scaling-proof.sh)"
	@echo "make skill-env       print export lines (ALC_URL, SKILL_API_TOKEN) for the improvement skill"

up: check-secrets check-image cluster image-build platform
	@echo "ALC is up: http://localhost:8080  (user: admin, password: make admin-password)"

check-secrets:
	@test -f $(SECRETS_FILE) || { \
	  echo "ERROR: $(SECRETS_FILE) is missing."; \
	  echo "       Copy infra/local.env.example to $(SECRETS_FILE) and fill in the values (empty is allowed)."; \
	  exit 1; }

check-image:
	@test -f Dockerfile || { echo "ERROR: no Dockerfile at the repository root; cannot build $(IMAGE)."; exit 1; }

cluster:
	terraform -chdir=$(TF_CLUSTER) init -input=false >/dev/null
	terraform -chdir=$(TF_CLUSTER) apply $(TF_FLAGS)

image-build: check-image
	docker build -t $(IMAGE) .
	k3d image import $(IMAGE) -c $(CLUSTER)

# The image ID is passed to the chart as a pod annotation, so a rebuilt image
# rolls the Deployments while an unchanged one leaves them alone.
platform: check-secrets
	terraform -chdir=$(TF_PLATFORM) init -input=false >/dev/null
	terraform -chdir=$(TF_PLATFORM) apply $(TF_FLAGS) \
	  -var "image_id=$$(docker image inspect -f '{{.Id}}' $(IMAGE))" \
	  -var "worker_demo_scaling=$(WORKER_DEMO_SCALING)"

image: check-secrets image-build platform

# Deleting the cluster removes everything the platform stage created, so its
# state (including generated passwords) is discarded with it.
down:
	terraform -chdir=$(TF_CLUSTER) init -input=false >/dev/null
	terraform -chdir=$(TF_CLUSTER) destroy $(TF_FLAGS)
	rm -f $(TF_PLATFORM)/terraform.tfstate $(TF_PLATFORM)/terraform.tfstate.backup

# The scaling demo: floor 0, cooldown 60 s, quick scale-down. `make up` or `make image`
# afterwards go back to the defaults unless WORKER_DEMO_SCALING=true is given again.
demo-scaling:
	$(MAKE) platform WORKER_DEMO_SCALING=true

default-scaling:
	$(MAKE) platform WORKER_DEMO_SCALING=false

# Burst of test mail, a sampled timeline and a Markdown report under scaling-proof/.
# Pass options with ARGS, e.g. make scaling-proof ARGS="--count 100 --apply-demo-values".
scaling-proof:
	scripts/scaling-proof.sh --context $(CONTEXT) --namespace $(NAMESPACE) $(ARGS)

status:
	$(KUBECTL) get pods -o wide
	$(KUBECTL) get scaledobject,hpa
	$(KUBECTL) get deployments,statefulsets

$(addprefix logs-,$(SERVICES)): logs-%:
	$(KUBECTL) logs -f --prefix --tail=200 --max-log-requests=10 -l app.kubernetes.io/name=alc,app.kubernetes.io/component=$*

admin-password:
	@$(KUBECTL) get secret alc-secrets -o jsonpath='{.data.ADMIN_PASSWORD}' | base64 --decode; echo

# For the improvement skill: eval "$$(make skill-env)". Prints the local backend's URL
# and the skill API token from the cluster secret to stdout only; nothing is written to
# a file. Empty token: set SKILL_API_TOKEN in secrets/local.env and run make platform.
# The token is shell-quoted (printf %q, SHELL is bash), so eval sets it verbatim.
skill-env:
	@token="$$($(KUBECTL) get secret alc-secrets -o jsonpath='{.data.SKILL_API_TOKEN}' | base64 --decode)"; \
	  test -n "$$token" || { echo "SKILL_API_TOKEN is empty in alc-secrets; set it in $(SECRETS_FILE) and run make platform." >&2; exit 1; }; \
	  echo "export ALC_URL=http://localhost:8080"; \
	  printf 'export SKILL_API_TOKEN=%q\n' "$$token"
