# fdo-verify: common commands. CASE is a case folder (default: the synthetic demo case).
PY ?= python3
REPO := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
CASE ?= $(REPO)/cases/synthetic/transfer_demo
PROFILE ?= $(CASE)/verification_profile.toml

.PHONY: help install lint test check demo profile conform compare levels clean

help:
	@echo "install   pip install -e .[dev]"
	@echo "lint      ruff check and format check"
	@echo "test      public tests on synthetic data (what CI runs)"
	@echo "check     lint + test"
	@echo "demo      compare on the synthetic case (no data needed)"
	@echo "profile   validate PROFILE"
	@echo "conform   RUN=<folder> against PROFILE (V0)"
	@echo "compare   RUN=<folder> REFERENCE=<bundle> against PROFILE (V1/V2)"
	@echo "levels    RUN=<folder> one table of the levels from results/"

install:
	$(PY) -m pip install -e ".[dev]"

lint:
	ruff check $(REPO)/src $(REPO)/tests/public
	ruff format --check $(REPO)/src $(REPO)/tests/public

test:
	$(PY) -m pytest -q $(REPO)/tests/public

check: lint test

demo:
	$(PY) -m fdo_verify demo --out $(REPO)/build/demo

profile:
	$(PY) -m fdo_verify profile --file $(PROFILE)

conform:
	$(PY) -m fdo_verify conform --run $(RUN) --profile $(PROFILE) --out $(CASE)/results/conform

compare:
	$(PY) -m fdo_verify compare --run $(RUN) --reference $(REFERENCE) --profile $(PROFILE) --out $(CASE)/results/compare

levels:
	$(PY) -m fdo_verify report --run $(RUN) --conformance $(CASE)/results/conform --verdict $(CASE)/results/compare \
	    --comparison $(CASE)/results/diagnose --out $(CASE)/results/levels

clean:
	rm -rf $(REPO)/build $(CASE)/results
