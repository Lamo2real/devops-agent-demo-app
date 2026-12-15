SHELL := /bin/bash
VENV  := .venv
PY    := $(VENV)/bin/python
STAMP := $(VENV)/.installed

.DEFAULT_GOAL := help
help: ## Show targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

$(STAMP): requirements-dev.txt
	@if command -v uv >/dev/null; then uv venv -q --allow-existing -p 3.13 $(VENV) && uv pip install -q --python $(PY) -r requirements-dev.txt; \
	else python3 -m venv $(VENV) && $(PY) -m pip install -q -r requirements-dev.txt; fi
	@touch $(STAMP)

test: $(STAMP) ## Unit tests, Terraform fmt/validate/mock tests (no AWS needed)
	AWS_DEFAULT_REGION=eu-north-1 TABLE_NAME=test $(PY) -m pytest -q
	@if command -v node >/dev/null; then node --test web/tests/*.test.js ; else echo "node not installed, game tests skipped"; fi
	terraform fmt -check -recursive terraform
	$(VENV)/bin/cfn-lint cloudformation/bootstrap.yaml
	TF_DATA_DIR=.terraform-test terraform -chdir=terraform/main init -backend=false -input=false >/dev/null
	TF_DATA_DIR=.terraform-test terraform -chdir=terraform/main validate
	TF_DATA_DIR=.terraform-test terraform -chdir=terraform/main test

.PHONY: help test
