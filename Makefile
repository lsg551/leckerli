help:	## Show this help and exit.
	@egrep -h '\s##\s' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m  %-30s\033[0m %s\n", $$1, $$2}'

.PHONY: docs
docs:	## Serve the documentation locally at http://localhost:8000 
	@command -v uvx >/dev/null || { echo >&2 "❌ Running docs locally requires uvx: https://github.com/astral-sh/uv"; exit 1; }
	uvx --with mkdocs --with mkdocs-material --with mkdocs-git-revision-date-localized-plugin \
		mkdocs serve -w ./docs

