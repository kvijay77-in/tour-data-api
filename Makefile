.PHONY: help install install-dev install-sam build validate deploy deploy-dev deploy-env guard-env check-nested-stacks \
	local-api sync test test-ci test-coverage logs logs-function logs-tail clean delete cleanup-tour-tables \
	seed-app-config seed-notification-rules seed-payment-secrets setup-notification-push invoke package lint format format-check check \
	provision-tour generate-test-data all check-config dev-test-setup

# Auto-detect Python: prefer project venv, then system python3/python
# Project venv has the required dependencies (boto3, pytest, etc.)
ifneq (,$(wildcard .venv/bin/python))
  PYTHON := .venv/bin/python
  $(info Using project virtual environment: $(PYTHON))
else
  PYTHON := $(shell command -v python3 2>/dev/null || command -v python 2>/dev/null)
  $(info Using system Python: $(PYTHON))
  ifeq ($(PYTHON),)
    $(error No Python found. Create a virtual environment with 'python3 -m venv .venv' or install Python 3.11+)
  endif
endif
PIP := $(PYTHON) -m pip

# Python code covered by lint, format and format-check. Tool settings live in pyproject.toml.
PY_PATHS := src scripts

help: ## Show this help message
	@echo 'Usage: make [target]'
	@echo ''
	@echo 'Available targets:'
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: install-sam install-dev ## Install AWS SAM CLI and development dependencies

install-dev: ## Install development and layer dependencies
	$(PIP) install -r requirements-dev.txt -r scripts/requirements.txt -r src/layers/common/requirements.txt \
		-r src/layers/payments/requirements.txt

install-sam: ## Install (or upgrade to) the latest AWS SAM CLI
	$(PIP) install --upgrade aws-sam-cli

build: ## Build SAM application
	sam build

validate: ## Validate SAM templates (main and nested)
	sam validate --lint
	sam validate --lint --template-file stacks/payments/template.yaml --region $(or $(REGION),ap-south-1)

# Terminal deployments (dev only) use the least-privilege terminal deploy role created by
# cloudformation/deploy-access.yaml: run with AWS_PROFILE=<terminal-role-profile>.
# test (develop branch) and prod (main branch) are deployed from GitHub Actions only.
# See docs/guides/aws-deploy-access-setup.md.
deploy: deploy-dev ## Alias of deploy-dev

# Generic deploy used by the targets below and by GitHub Actions: build, sam deploy, then seed defaults.
#   ENV              dev | test | prod (test and prod are refused outside CI)
#   SAM_DEPLOY_FLAGS extra `sam deploy` flags (CI passes --no-confirm-changeset --no-fail-on-empty-changeset)
# Seeding is insert-only and safe to re-run; the deploy roles may only GetItem/PutItem on those two tables.
ENV ?= dev
SAM_CONFIG_ENV = $(if $(filter dev,$(ENV)),default,$(ENV))
SAM_DEPLOY_FLAGS ?=

# Seed commands, shared by deploy-env and the seed-* targets (no recursive make, so the Makefile is read once).
define SEED_APP_CONFIG_CMD
$(PYTHON) scripts/seed_app_config.py --table-name $(or $(STACK_NAME),dev)-AppConfig --region $(or $(REGION),ap-south-1)
endef

define SEED_NOTIFICATION_RULES_CMD
$(PYTHON) scripts/seed_notification_rules.py --table-name $(or $(STACK_NAME),dev)-NotificationRule --region $(or $(REGION),ap-south-1)
endef

define SEED_PAYMENT_SECRETS_CMD
$(PYTHON) scripts/seed_payment_secrets.py --stack-name $(or $(STACK_NAME),dev) --region $(or $(REGION),ap-south-1)
endef

guard-env: # Validate ENV and refuse test/prod deployments outside GitHub Actions (which sets CI=true)
	@case "$(ENV)" in dev|test|prod) ;; *) echo "ENV must be dev, test or prod (got '$(ENV)')."; exit 1;; esac
	@if [ "$(ENV)" != "dev" ] && [ "$$CI" != "true" ]; then \
		echo "$(ENV) is deployed from GitHub Actions only (test: develop branch, prod: main branch). See docs/guides/deployment.md."; \
		exit 1; \
	fi

check-nested-stacks: guard-env # Stop if the deployment would remove a deployed nested stack
	@$(PYTHON) scripts/check_nested_stacks.py --config-env $(SAM_CONFIG_ENV)

# The stack being deployed is always the one seeded.
deploy-env: override STACK_NAME = $(ENV)
deploy-env: guard-env check-nested-stacks build # Build, deploy and seed (usage: make deploy-env ENV=dev|test|prod)
	@ACCOUNT_ID=$$(aws sts get-caller-identity --query Account --output text) || exit 1; \
	sam deploy --config-env $(SAM_CONFIG_ENV) --s3-bucket tour-data-api-sam-$(ENV)-$$ACCOUNT_ID $(SAM_DEPLOY_FLAGS)
	$(SEED_APP_CONFIG_CMD)
	$(SEED_NOTIFICATION_RULES_CMD)
	@if [ "$(ENV)" != "prod" ]; then $(SEED_PAYMENT_SECRETS_CMD); fi

deploy-dev: override ENV := dev
deploy-dev: deploy-env ## Build, deploy to dev and seed AppConfig/NotificationRule

local-api: build ## Start API locally
	sam local start-api

sync: ## Sync changes to AWS (fast iteration)
	sam sync --watch

test: ## Run unit tests
	$(PYTHON) -m pytest tests/ -v

test-ci: ## Run tests with XML coverage report (used by CI)
	$(PYTHON) -m pytest tests/ -v --cov=src --cov-report=xml --cov-report=term

test-coverage: ## Run tests with coverage report
	$(PYTHON) -m pytest tests/ --cov=src --cov-report=html --cov-report=term

logs: ## Tail logs for all functions (or specific: make logs FUNCTION=GetActiveTourFunction)
ifdef FUNCTION
	sam logs -n $(FUNCTION) --tail
else
	sam logs --tail
endif

logs-function: ## Tail logs for specific function (usage: make logs-function FUNCTION=GetActiveTourFunction)
	sam logs -n $(FUNCTION) --tail

logs-tail: ## Alias for logs-function (usage: make logs-tail FUNCTION=CreateCheckinFunction)
	sam logs -n $(FUNCTION) --tail

clean: ## Clean build artifacts
	rm -rf .aws-sam

delete: ## Delete stack and tour-specific tables (needs admin credentials; deploy roles cannot delete)
	@echo "WARNING: This will delete the entire stack and all tour-specific DynamoDB tables!"
	@printf "Are you sure? [y/N] "; \
	read REPLY; \
	case "$$REPLY" in \
		[Yy]*) \
			echo ""; \
			echo "--- Cleaning up tour-specific tables ---"; \
			$(PYTHON) scripts/cleanup_tour_tables.py --stack-name $(or $(STACK_NAME),dev) --confirm; \
			echo ""; \
			echo "--- Deleting CloudFormation stack ---"; \
			sam delete; \
			;; \
		*) \
			echo "Aborted."; \
			;; \
	esac

cleanup-tour-tables: ## Delete tour-specific DynamoDB tables (dry run by default, use CONFIRM=true to delete)
	@if [ "$(CONFIRM)" = "true" ]; then \
		$(PYTHON) scripts/cleanup_tour_tables.py --stack-name $(or $(STACK_NAME),dev) --confirm; \
	else \
		$(PYTHON) scripts/cleanup_tour_tables.py --stack-name $(or $(STACK_NAME),dev); \
	fi

seed-app-config: ## Seed AppConfig table defaults (usage: make seed-app-config [STACK_NAME=dev] [REGION=ap-south-1])
	$(SEED_APP_CONFIG_CMD)

seed-notification-rules: ## Seed NotificationRule table defaults
	$(SEED_NOTIFICATION_RULES_CMD)

seed-payment-secrets: ## Create the mock payment gateway secret, dev/test only (usage: make seed-payment-secrets [STACK_NAME=dev] [REGION=ap-south-1])
	$(SEED_PAYMENT_SECRETS_CMD)

setup-notification-push: ## Configure SSM Expo tokens and optional notification seeds
	$(PYTHON) scripts/setup_notification_push.py \
		--stack-name $(or $(STACK_NAME),dev) \
		--region $(or $(REGION),ap-south-1) \
		$(if $(RIDER_TOKEN),--rider-token "$(RIDER_TOKEN)",) \
		$(if $(MGMT_TOKEN),--mgmt-token "$(MGMT_TOKEN)",) \
		$(if $(OVERWRITE),--overwrite,) \
		$(if $(SEED_RULES),--seed-notification-rules,) \
		$(if $(SEED_APP_CONFIG),--seed-app-config,)

invoke: ## Invoke a function locally (usage: make invoke FUNCTION=GetActiveTourFunction EVENT=events/test.json)
	sam local invoke $(FUNCTION) -e $(EVENT)

package: build ## Package application for deployment
	sam package --output-template-file packaged.yaml

lint: pylint ## Lint Python code (src and scripts; rules in pyproject.toml)
	sam validate --lint --template-file template.yaml
	sam validate --lint --template-file cloudformation/github-oidc.yaml
	sam validate --lint --template-file cloudformation/consumer-read-access.yaml
# deploy-access is skipped for now since bundled action doesn't know the new actions.
# sam validate --lint --template-file cloudformation/deploy-access.yaml
	sam validate --lint --template-file stacks/payments/template.yaml --region $(or $(REGION),ap-south-1)

pylint: ## Lint Python code (src and scripts; rules in pyproject.toml)
	$(PYTHON) -m pylint $(PY_PATHS)

format: ## Format Python code with Black (src and scripts)
	$(PYTHON) -m black $(PY_PATHS)

format-check: ## Check formatting without changing files (used by CI)
	$(PYTHON) -m black --check $(PY_PATHS)

check: lint format-check test ## Run the checks CI runs before build (lint, format-check, test)

provision-tour: ## Provision a new tour (usage: make provision-tour TOUR_ID=TOT-2026 TOUR_NAME="Tour of Tamilnadu 2026" START_DATE=2026-02-10 END_DATE=2026-02-17 RIDE_COUNT=8)
	@if [ -z "$(TOUR_ID)" ] || [ -z "$(TOUR_NAME)" ] || [ -z "$(START_DATE)" ] || [ -z "$(END_DATE)" ] || [ -z "$(RIDE_COUNT)" ]; then \
		echo "Usage: make provision-tour TOUR_ID=<id> TOUR_NAME=\"<name>\" START_DATE=YYYY-MM-DD END_DATE=YYYY-MM-DD RIDE_COUNT=<n> [STACK_NAME=dev] [ENV=dev] [DESCRIPTION=\"...\"]"; \
		exit 1; \
	fi
	$(PYTHON) scripts/provision_tour.py \
		--stack-name $(or $(STACK_NAME),dev) \
		--tour-id $(TOUR_ID) \
		--name "$(TOUR_NAME)" \
		--start-date $(START_DATE) \
		--end-date $(END_DATE) \
		--ride-count $(RIDE_COUNT) \
		--environment $(or $(ENV),dev) \
		$(if $(DESCRIPTION),--description "$(DESCRIPTION)",) \
		$(if $(SUBSCRIPTION_ID),--subscription-id $(SUBSCRIPTION_ID),)

generate-test-data: ## Generate test data from scenario template (usage: make generate-test-data SCENARIO=scripts/test_data/scenario_tot_2026.yaml [STACK_NAME=dev] [SEED=42])
	@if [ -z "$(SCENARIO)" ]; then \
		echo "Usage: make generate-test-data SCENARIO=<path-to-yaml> [STACK_NAME=dev] [SEED=42] [DRY_RUN=true]"; \
		exit 1; \
	fi
	$(PYTHON) scripts/generate_test_data.py \
		--scenario $(SCENARIO) \
		--stack-name $(or $(STACK_NAME),dev) \
		$(if $(SEED),--seed $(SEED),) \
		$(if $(filter true,$(DRY_RUN)),--dry-run,) \
		$(if $(REGION),--region $(REGION),)

all: validate build test deploy ## Run full pipeline: validate, build, test, deploy

check-config: ## Run preflight checks before deployment
	@bash scripts/preflight-check.sh

dev-test-setup: ## Export env vars for dev API testing (use with: source <(make dev-test-setup))
	@bash scripts/dev-test-setup.sh
