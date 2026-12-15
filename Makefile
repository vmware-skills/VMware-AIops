.PHONY: test-setup test test-collect test-capability
# Prepare separately: testing never silently synchronizes dependencies.
test-setup:
	uv sync --locked --all-extras

test:
	uv run --no-sync python -m pytest tests --strict-markers -o addopts= -m 'not lab and not capability' -ra $(PYTEST_ARGS)

test-collect:
	uv run --no-sync python -m pytest tests --strict-markers -o addopts= -m 'not lab and not capability' --collect-only -q $(PYTEST_ARGS)

test-capability:
	uv run --no-sync python -m pytest tests --strict-markers -o addopts= -m capability -ra $(PYTEST_ARGS)
