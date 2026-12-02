.PHONY: up down logs test lint migrate

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f

test:
	docker compose exec backend pytest -v

lint:
	docker compose exec backend ruff check . && docker compose exec backend mypy app

migrate:
	docker compose exec backend alembic upgrade head