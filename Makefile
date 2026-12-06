.PHONY: up down logs test lint typecheck seed backup pause-all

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

seed:
	uv run python scripts/seed.py

backup:
	./scripts/backup.sh

pause-all:
	docker compose exec -T redis redis-cli SET ts:control:pause_all 1
	@echo "Global pause-all activated."
