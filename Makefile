.PHONY: up test down reset

up: ## Create .env if needed, then build and start everything
	python3 scripts/setup_env.py
	docker compose up --build --wait

test: ## Run the test suite against a separate test database
	python3 scripts/setup_env.py
	docker compose run --build --rm test

down: ## Stop everything, keep the data
	docker compose down

reset: ## Stop everything and delete the local database
	docker compose down --volumes
