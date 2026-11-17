# =====================================================================
# kb-site task runner
#
# NOTE (Windows): `make` is not installed by default on Windows.
#   Use the PowerShell equivalent instead:  .\scripts\dev.ps1 help
#   This Makefile targets WSL / Git Bash / macOS / Linux.
#
# Batch-1 targets are fully functional. Targets whose dependencies land
# in a later batch print an explicit "not available yet" message rather
# than failing with a confusing error.
# =====================================================================

COMPOSE        ?= docker compose
CORE_FILE      := deploy/docker-compose.core.yml
FULL_FILE      := deploy/docker-compose.yml
LOWMEM_FILE    := deploy/docker-compose.low-memory.yml
DC_CORE        := $(COMPOSE) -f $(CORE_FILE)
# 全栈默认叠加低内存档（目标机 2 核 2G）：1 个 uvicorn worker、celery 并发 1、
# redis 96MB、postgres 30 连接，并给每个容器加内存上限。
# 大机器上想跑不限额的默认档：make up-full KBSTACK_PROFILE=default
# 后端栈不叠加：本档还定义了 worker/beat/nginx/frontend。
ifeq ($(KBSTACK_PROFILE),default)
DC_FULL        := $(COMPOSE) -f $(FULL_FILE)
else
DC_FULL        := $(COMPOSE) -f $(FULL_FILE) -f $(LOWMEM_FILE)
endif
BACKEND        := backend
ENV_FILE       := .env

.DEFAULT_GOAL  := help
SHELL          := /bin/sh

.PHONY: help env up down up-full down-full restart ps logs logs-app build rebuild \
        migrate revision downgrade migrate-core seed admin test lint format \
        backup restore shell dbshell clean health

help: ## Show this help
	@echo "kb-site make targets"
	@echo "--------------------"
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "Batch 1 usable now : env up down up-full ps logs build migrate-core backup shell dbshell clean health"
	@echo "Later batches      : seed admin test lint revision downgrade restore"

env: ## Create .env from .env.example if missing
	@if [ -f $(ENV_FILE) ]; then \
	  echo ".env already exists, leaving it untouched"; \
	else \
	  cp .env.example $(ENV_FILE); \
	  echo "created .env -- EDIT SECRET_KEY AND SEED_ADMIN_PASSWORD BEFORE GOING LIVE"; \
	fi

up: ## Start the backend-only stack (postgres + redis + api)
	@$(MAKE) env
	@$(DC_CORE) --env-file $(ENV_FILE) up -d --build
	@echo ""
	@echo "stack is up. health check:"
	@echo "  curl http://localhost:8000/health"

up-full: ## Start the full stack including nginx + frontend (needs batch 14+)
	@if [ ! -f frontend/package.json ]; then \
	  echo "frontend/package.json is not delivered yet (batch 14)."; \
	  echo "use 'make up' for the backend-only stack."; \
	  exit 1; \
	fi
	@$(MAKE) env
	@$(DC_FULL) --env-file $(ENV_FILE) up -d --build
	@echo "full stack is up: http://localhost"

down: ## Stop the backend-only stack
	@$(DC_CORE) --env-file $(ENV_FILE) down

down-full: ## Stop the full stack
	@$(DC_FULL) --env-file $(ENV_FILE) down

restart: ## Restart the api container
	@$(DC_CORE) --env-file $(ENV_FILE) restart app

ps: ## List containers (works with either stack)
	@docker ps -a --filter "name=kbsite-" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"

logs: ## Tail the api log (works with either stack)
	@docker logs -f --tail=100 kbsite-app

logs-app: ## Tail api logs only (alias of logs)
	@docker logs -f --tail=100 kbsite-app

build: ## Build images without starting
	@$(DC_CORE) --env-file $(ENV_FILE) build

rebuild: ## Rebuild images from scratch (no cache)
	@$(DC_CORE) --env-file $(ENV_FILE) build --no-cache

migrate-core: ## Run alembic upgrade head inside the container (works with either stack)
	@if [ ! -d $(BACKEND)/alembic ]; then \
	  echo "backend/alembic is not delivered yet (batch 4)."; \
	  exit 1; \
	fi
	@docker exec kbsite-app alembic upgrade head

migrate: migrate-core ## Alias of migrate-core

revision: ## Autogenerate a new migration: make revision m="add x"
	@if [ ! -d $(BACKEND)/alembic ]; then \
	  echo "backend/alembic is not delivered yet (batch 4)."; \
	  exit 1; \
	fi
	@docker exec kbsite-app alembic revision --autogenerate -m "$(m)"

downgrade: ## Roll back one migration
	@docker exec kbsite-app alembic downgrade -1

seed: ## Load the demo knowledge base (works with either stack)
	@if [ ! -f scripts/seed_demo.py ]; then \
	  echo "scripts/seed_demo.py is not delivered yet (batch 13)."; \
	  exit 1; \
	fi
	@tmp="/tmp/kbsite-run-$$RANDOM"; \
	  docker exec kbsite-app mkdir -p "$$tmp/scripts"; \
	  docker cp scripts/seed_demo.py kbsite-app:$$tmp/scripts/; \
	  docker cp scripts/_b5_support.py kbsite-app:$$tmp/scripts/; \
	  docker exec -w "$$tmp/scripts" kbsite-app python -m seed_demo; \
	  rc=$$?; docker exec kbsite-app rm -rf "$$tmp"; exit $$rc

admin: ## Create / reset the admin account (works with either stack)
	@if [ ! -f scripts/create_admin.py ]; then \
	  echo "scripts/create_admin.py is not delivered yet (batch 13)."; \
	  exit 1; \
	fi
	@tmp="/tmp/kbsite-run-$$RANDOM"; \
	  docker exec kbsite-app mkdir -p "$$tmp/scripts"; \
	  docker cp scripts/create_admin.py kbsite-app:$$tmp/scripts/; \
	  docker exec -w "$$tmp/scripts" kbsite-app python -m create_admin; \
	  rc=$$?; docker exec kbsite-app rm -rf "$$tmp"; exit $$rc

test: ## Run the backend test suite (works with either stack)
	@if [ ! -d $(BACKEND)/tests ]; then \
	  echo "backend/tests is not delivered yet (batch 13)."; \
	  exit 1; \
	fi
	@docker exec kbsite-app pytest -q

lint: ## ruff + mypy
	@cd $(BACKEND) && ruff check . && mypy app

format: ## ruff format
	@cd $(BACKEND) && ruff format .

backup: ## Dump postgres + attachment volume into ./backup
	@sh scripts/backup.sh

restore: ## Restore from the newest backup: make restore f=backup/xxx.sql.gz
	@if [ -z "$(f)" ]; then echo "usage: make restore f=backup/<file>.sql.gz"; exit 1; fi
	@sh scripts/restore.sh "$(f)"

shell: ## Shell into the api container (works with either stack)
	@docker exec -it kbsite-app bash

dbshell: ## psql into the database (works with either stack)
	@docker exec -it kbsite-postgres psql -U kbsite -d kbsite

health: ## Probe the health endpoint (tries the core port, then nginx)
	@curl -fsS http://localhost:8000/health || curl -fsS http://localhost/health || echo "api not reachable"

clean: ## Stop everything and delete volumes (DESTROYS ALL DATA)
	@echo "This deletes postgres data, redis data and uploaded attachments."
	@read -p "Type yes to continue: " ans; \
	  if [ "$$ans" = "yes" ]; then \
	    $(DC_CORE) --env-file $(ENV_FILE) down -v --remove-orphans; \
	    $(DC_FULL) --env-file $(ENV_FILE) down -v --remove-orphans; \
	    echo "cleaned"; \
	  else \
	    echo "aborted"; \
	  fi
