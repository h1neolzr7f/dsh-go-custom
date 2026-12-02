.PHONY: test lint bench

PYTHON ?= python3

test:
	$(PYTHON) -m unittest discover -s tests -v

lint:
	$(PYTHON) -m py_compile tools/*.py tests/*.py
	@if command -v shellcheck >/dev/null 2>&1; then shellcheck tools/build.sh tools/dsh-migrate.sh; fi

bench:
	$(PYTHON) tools/bench_repack.py
