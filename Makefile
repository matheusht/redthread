.PHONY: help verify specs test ci install dev

help:  ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

verify:  ## Run full 6-pillar RedThread v2 verification suite
	python3 verify.py

specs:  ## Run exhaustive TLA+ statechart verification
	python3 specs/check_statecharts.py

test:  ## Run pytest suite (zero mocks, zero network)
	PYTHONPATH=src pytest -v

ci: verify specs test  ## Run full local CI gate

install:  ## Install RedThread v2 (zero runtime dependencies)
	pip install -e .

dev:  ## Install RedThread v2 with pytest dev extra
	pip install -e ".[dev]"
