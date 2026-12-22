.PHONY: setup data run test lint local-cloud clean
PY ?= python3

setup:            ## install everything (use a virtual environment)
	$(PY) -m pip install -e ".[dev]"
data:             ## generate three days of synthetic source data
	$(PY) scripts/generate_data.py
run: data         ## run the pipeline on this machine
	$(PY) -m lakehouse.pipeline
test:
	$(PY) -m pytest -q
lint:
	$(PY) -m ruff check . && $(PY) -m ruff format --check .
local-cloud:      ## deploy to a simulated AWS, attack it, check the repairs
	$(PY) scripts/local_cloud.py
clean:
	rm -rf data dist .pytest_cache .ruff_cache
