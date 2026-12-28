.PHONY: up test cases down reset

up: ## Create .env if needed, then build and start everything
	python3 scripts/setup_env.py
	docker compose up --build --wait

test: ## Run the test suite against a separate test database
	python3 scripts/setup_env.py
	docker compose run --build --rm test

cases: ## Run the hand-written cases with the real model. Needs ANTHROPIC_API_KEY in .env, costs money
	python3 scripts/setup_env.py
	docker compose run --build --rm test pytest -m live -s tests/test_cases.py

down: ## Stop everything, keep the data
	docker compose down

reset: ## Stop everything and delete the local database
	docker compose down --volumes
