.PHONY: up down logs test lint typecheck security seed backup pause-all

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

test:
	uv run pytest -v

lint:
	uv run ruff check .

typecheck:
	uv run mypy libs services agents

security: lint typecheck test
	uv run bandit -r libs services agents -q
	uv run pip-audit --strict --skip-editable
	uv run python scripts/check_secret_scope.py

seed:
	uv run python scripts/seed.py

backup:
	./scripts/backup.sh

pause-all:
	docker compose exec -T redis redis-cli SET ts:control:pause_all 1
	@echo "Global pause-all activated."
