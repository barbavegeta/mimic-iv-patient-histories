# Full run on the credentialed MIMIC-IV data, on the machine that holds it:
#
#     make full-run                         (optional: THREADS=4 MEMORY=8GB)
#
# MIMIC_IV_DIR (and MIMIC_IV_VERSION, default 3.1) come from .env, which is never committed: copy
# .env.example. The DuckDB database and the step markers go to data/full/, and the only outputs are the
# small-cell-suppressed aggregates in outputs/aggregate/. Nothing in data/ or outputs/ can be committed.
# A finished load and histories build are reused by later runs; `make full-clean` removes them.

-include .env

MIMIC_IV_VERSION ?= 3.1
THREADS ?= 2
MEMORY ?= 4GB
FULL_DIR := data/full
FULL_DB := $(FULL_DIR)/mimic_iv_$(MIMIC_IV_VERSION).duckdb
DATA_DIR := $(subst ",,$(MIMIC_IV_DIR))
OUT_DIR ?= outputs/aggregate
OPTS := --threads $(THREADS) --memory-limit $(MEMORY)

.PHONY: full-run full-clean demo-run

full-run: $(FULL_DIR)/histories-$(MIMIC_IV_VERSION).done
	uv run mimic-histories analyse --db $(FULL_DB) --out $(OUT_DIR) $(OPTS)

$(FULL_DIR)/loaded-$(MIMIC_IV_VERSION).done:
	@test -n "$(DATA_DIR)" || { echo "set MIMIC_IV_DIR in .env (copy .env.example)" >&2; exit 2; }
	mkdir -p $(FULL_DIR)
	uv run mimic-histories plan > /dev/null
	uv run mimic-histories build-db --data-dir "$(DATA_DIR)" --mimic-version $(MIMIC_IV_VERSION) \
	    --db $(FULL_DB) $(OPTS)
	touch $@

$(FULL_DIR)/histories-$(MIMIC_IV_VERSION).done: $(FULL_DIR)/loaded-$(MIMIC_IV_VERSION).done
	uv run mimic-histories histories --db $(FULL_DB) $(OPTS)
	touch $@

full-clean:
	rm -f $(FULL_DIR)/*.done $(FULL_DIR)/*.duckdb $(FULL_DIR)/*.duckdb.wal $(FULL_DIR)/*.load.json

# The same analysis on the open demo (shape run only; demo settings, outputs/demo/).
demo-run:
	uv run mimic-histories analyse
