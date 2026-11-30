.RECIPEPREFIX := >
SHELL := /bin/bash
CLUSTER_NAME ?= jobplatform
NAMESPACE ?= jobs
GRAFANA ?= true
export CLUSTER_NAME NAMESPACE GRAFANA
# Local settings (D21). Command line wins: make build REGISTRY_MIRROR=
ifeq ($(origin REGISTRY_MIRROR),undefined)
-include environment/local.env
endif
export REGISTRY_MIRROR
PYTHON_BASE_DIGEST = sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
BASE_IMAGE_ARG = $(if $(REGISTRY_MIRROR),--build-arg BASE_IMAGE=$(REGISTRY_MIRROR)/library/python:3.12-slim@$(PYTHON_BASE_DIGEST))

.PHONY: help cluster-up cluster-down verify-env app-install app-test app-lint app-format app-build chart-test chart-lint build deploy undeploy build-deploy e2e e2e-selftest scripts-test scripts-lint stress chaos readme-check

help:
> @echo "Targets:"
> @grep -E '^[a-z][a-z0-9-]*:' Makefile | cut -d: -f1 | sort -u | paste -sd' ' | fold -s -w 78 | sed 's/^/  /'
> @echo "Variables: CLUSTER_NAME=$(CLUSTER_NAME) NAMESPACE=$(NAMESPACE) GRAFANA=$(GRAFANA) VENV=$(VENV)"
> @echo "Users: make user-add NAME=alice, make user-token NAME=alice, make user-del NAME=alice"

cluster-up:
> ./environment/setup.sh

cluster-down:
> ./environment/teardown.sh

verify-env:
> ./environment/verify.sh

# Users of the job API (D23). Example: make user-add NAME=alice
.PHONY: user-add user-del user-token
NAME ?=
user-add:
> @test -n "$(NAME)" || { echo "usage: make user-add NAME=<name>"; exit 2; }
> ./environment/user.sh add $(NAME)

user-del:
> @test -n "$(NAME)" || { echo "usage: make user-del NAME=<name>"; exit 2; }
> ./environment/user.sh del $(NAME)

# Prints the token and stores it in ~/.config/kjob/token.
user-token:
> @test -n "$(NAME)" || { echo "usage: make user-token NAME=<name>"; exit 2; }
> @./environment/user.sh token $(NAME)

# Venv location. On a Windows drive (/mnt/c) imports are slow: use a Linux path.
# Example: export VENV=$HOME/.venvs/k8infra
VENV ?= .venv
IMAGE ?= job-api:dev
# kjob is linked here, so it runs without activating the venv. Must be on PATH.
BIN_DIR ?= $(HOME)/.local/bin

.PHONY: install
# Everything in one venv: API, CLI, test and script dependencies, and kjob on PATH.
install: app-install cli-install

# Fails early with a hint when the venv lacks the API extras (boto3, fastapi).
.PHONY: need-api-deps
need-api-deps:
> @$(VENV)/bin/python -c "import boto3, fastapi" 2>/dev/null || \
>   { echo "missing Python packages in $(VENV). Run: make install"; exit 1; }

app-install:
> python3 -m venv $(VENV)
> $(VENV)/bin/pip install -q -e "application[api,dev]"

app-test:
> $(VENV)/bin/python -m pytest application/tests

app-lint:
> $(VENV)/bin/ruff check application
> $(VENV)/bin/ruff format --check application

app-format:
> $(VENV)/bin/ruff format application
> $(VENV)/bin/ruff check --fix application

# Regenerate application/requirements.lock inside the pinned base image. Needs Docker.
.PHONY: lock
lock:
> docker run --rm -v "$(CURDIR)/application:/src:ro" python:3.12-slim@$(PYTHON_BASE_DIGEST) sh -c \
>   'cp -r /src /tmp/app && pip install -q --root-user-action=ignore --disable-pip-version-check "/tmp/app[api]" >/dev/null && pip freeze --exclude jobplatform' \
>   | sed '1i # Exact versions of the API'"'"'s dependencies in the image (D9).\n# Generated in the pinned base image by `make lock`. Do not edit by hand.' \
>   > application/requirements.lock

app-build:
> docker build $(BASE_IMAGE_ARG) -t $(IMAGE) application

chart-test:
> $(VENV)/bin/python -m pytest -rs helm/tests

chart-lint:
> ./helm/tests/lint.sh

IMAGE_REPO ?= job-api
# Tag = hash of application/ (see scripts/image-tag.sh).
# $(eval) computes it on first use and stores it. Every use in one run sees the same value.
IMAGE_TAG ?= $(eval IMAGE_TAG := $(shell ./scripts/image-tag.sh))$(IMAGE_TAG)

build:
> docker build $(BASE_IMAGE_ARG) -t $(IMAGE_REPO):$(IMAGE_TAG) application
> kind load docker-image $(IMAGE_REPO):$(IMAGE_TAG) --name $(CLUSTER_NAME)

deploy:
> helm upgrade --install job-api helm/job-api --namespace $(NAMESPACE) --wait --timeout 3m \
>   --set image.repository=$(IMAGE_REPO) --set-string image.tag=$(IMAGE_TAG)

undeploy:
> helm uninstall job-api --namespace $(NAMESPACE)

build-deploy:
> $(MAKE) build
> $(MAKE) deploy

e2e:
> ./scripts/e2e.sh

e2e-selftest:
> ./scripts/tests/test_e2e_lib.sh
> ./scripts/tests/test_image_tag.sh
> ./scripts/tests/e2e_dry_run.sh

.PHONY: cli-install cli-uninstall cli-test cli-lint cli-format man

cli-install:
> python3 -m venv $(VENV)
> $(VENV)/bin/pip install -q -e application
> $(VENV)/bin/pip install -q -e "cli[dev]"
> mkdir -p $(BIN_DIR)
> ln -sf $(abspath $(VENV))/bin/kjob $(BIN_DIR)/kjob
> @echo "kjob linked to $(BIN_DIR)/kjob"
> @case ":$$PATH:" in *":$(BIN_DIR):"*) ;; *) echo "add $(BIN_DIR) to PATH to run kjob";; esac

cli-uninstall:
> rm -f $(BIN_DIR)/kjob

cli-test:
> $(VENV)/bin/python -m pytest cli/tests

cli-lint:
> $(VENV)/bin/ruff check cli
> $(VENV)/bin/ruff format --check cli

cli-format:
> $(VENV)/bin/ruff format cli
> $(VENV)/bin/ruff check --fix cli

man:
> $(VENV)/bin/click-man kjob --target cli/man

# Observability
.PHONY: obs-tools dashboard-gen chart-rules-test chart-schema-check e2e-observability

export PATH := $(CURDIR)/.tools/bin:$(PATH)
OBS_RULES := build/observability/rules.yaml
OBS_PY := scripts/gen_dashboard.py scripts/rules_from_chart.py tests/observability
OBS_RUFF := --isolated --line-length 100
OBS_TEMPLATES := --show-only templates/servicemonitor.yaml \
  --show-only templates/prometheusrule.yaml --show-only templates/dashboard-configmap.yaml
CRD_CATALOG := https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json

obs-tools:
> ./scripts/install_obs_tools.sh

dashboard-gen:
> $(VENV)/bin/python scripts/gen_dashboard.py

# Offline. Rule tests assume namespace "jobs".
chart-rules-test:
> mkdir -p build/observability
> helm template job-api helm/job-api --namespace jobs | $(VENV)/bin/python scripts/rules_from_chart.py - -o $(OBS_RULES)
> promtool check rules $(OBS_RULES)
> promtool test rules tests/observability/rules/*.test.yaml
> $(VENV)/bin/python -m pytest tests/observability
> $(VENV)/bin/ruff check $(OBS_RUFF) --select E,F,I,B,UP $(OBS_PY)
> $(VENV)/bin/ruff format $(OBS_RUFF) --check $(OBS_PY)

# Needs network. Fetches CRD schemas.
chart-schema-check:
> helm template job-api helm/job-api --namespace jobs $(OBS_TEMPLATES) | kubeconform -strict -summary \
>   -schema-location default -schema-location '$(CRD_CATALOG)'

# Needs cluster: make cluster-up, deployed chart.
e2e-observability:
> ./scripts/e2e_observability.sh
# Scripts, CI and README
SCRIPTS_PY := scripts/stress.py scripts/chaos.py scripts/check_readme.py scripts/lib tests/scripts environment/docker_auth.py
SCRIPTS_RUFF := --isolated --line-length 100
STRESS_ARGS ?=
CHAOS_ARGS ?=

scripts-test: need-api-deps
> $(VENV)/bin/python -m pytest tests/scripts

scripts-lint:
> $(VENV)/bin/ruff check $(SCRIPTS_RUFF) --select E,F,I,B,UP $(SCRIPTS_PY)
> $(VENV)/bin/ruff format $(SCRIPTS_RUFF) --check $(SCRIPTS_PY)

# Needs the cluster and the deployed chart. Example: make stress STRESS_ARGS="--jobs 200"
stress: need-api-deps
> $(VENV)/bin/python scripts/stress.py $(STRESS_ARGS)

# Needs the cluster and the deployed chart. Example: make chaos CHAOS_ARGS="--scenario pod-kill"
chaos: need-api-deps
> $(VENV)/bin/python scripts/chaos.py $(CHAOS_ARGS)

readme-check:
> $(VENV)/bin/python scripts/check_readme.py
