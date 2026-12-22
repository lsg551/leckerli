.PHONY: help build lint format typecheck test coverage check

help:	## Show this help and exit.
	@egrep -h '\s##\s' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m  %-30s\033[0m %s\n", $$1, $$2}'

build:	## Build the wheel and sdist distributions
	uv build

lint:	## Check formatting and linting
	uv run ruff format --check
	uv run ruff check

format:	## Auto-format and auto-fix the code
	uv run ruff format
	uv run ruff check --fix

typecheck:	## Type-check the code
	uv run ty check

test:	## Run the test suite
	uv run pytest

# In CI, where GITHUB_STEP_SUMMARY is set, the markdown coverage report is
# appended to the job summary; locally only the terminal report is produced.
coverage:	## Run the test suite with a coverage report
	uv run pytest --cov=leckerli --cov-report=term-missing \
		$(if $(GITHUB_STEP_SUMMARY),--cov-report=markdown-append:$(GITHUB_STEP_SUMMARY))

check: lint typecheck test	## Run all checks
