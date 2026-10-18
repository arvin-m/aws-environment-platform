.PHONY: check lint format typecheck test terraform

TERRAFORM_DIRS := $(sort $(dir $(wildcard infra/*/versions.tf infra/*/*/versions.tf)))

check: lint typecheck test terraform

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .
	terraform fmt -recursive infra

typecheck:
	uv run mypy

test:
	uv run pytest

terraform:
	terraform fmt -check -recursive infra
	@for d in $(TERRAFORM_DIRS); do \
		TF_DATA_DIR=.terraform-validate terraform -chdir=$$d init -backend=false -input=false >/dev/null && \
		TF_DATA_DIR=.terraform-validate terraform -chdir=$$d validate -no-color || exit 1; \
	done
