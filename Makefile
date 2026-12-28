.PHONY: up test cases eval eval-report down reset

up: ## Create .env if needed, then build and start everything
	python3 scripts/setup_env.py
	docker compose up --build --wait

test: ## Run the web tests, then the main suite against a separate test database
	python3 scripts/setup_env.py
	docker compose run --build --rm web-test
	docker compose run --build --rm test

cases: ## Run the hand-written cases with the real model. Needs ANTHROPIC_API_KEY in .env, costs money
	python3 scripts/setup_env.py
	docker compose run --build --rm test pytest -m live -s tests/test_cases.py

SPLIT ?= dev
SYSTEM ?= agent baseline
eval: ## Run the evaluation with the real model: make eval SPLIT=dev, or held_out. Costs money
	python3 scripts/setup_env.py
	docker compose run --build --rm -e PYTHONPATH=tests -v "$(CURDIR)/eval/results:/srv/eval/results" test \
		python -m eval.run --split $(SPLIT) --system $(SYSTEM)

eval-report: ## Print the results table from the saved results. Free
	docker compose run --build --rm --no-deps -v "$(CURDIR)/eval/results:/srv/eval/results" test \
		python -m eval.report --mistakes

down: ## Stop everything, keep the data
	docker compose down

reset: ## Stop everything and delete the local database
	docker compose down --volumes
