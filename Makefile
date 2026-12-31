ifeq ($(wildcard .venv/Scripts/python.exe),.venv/Scripts/python.exe)
PYTHON := .venv/Scripts/python.exe
else ifneq ($(wildcard .venv/bin/python),)
PYTHON := .venv/bin/python
else
PYTHON := python
endif

.PHONY: eval eval-holdout eval-compare test

eval:
	$(PYTHON) eval/score.py --out-json eval/results.json --out-md eval/results.md

eval-holdout:
	$(PYTHON) eval/score.py --seed $(or $(SEED),999) --out-json eval/holdout_results.json --out-md eval/holdout_results.md

eval-compare:
	$(PYTHON) eval/compare.py eval/baseline.json eval/results.json --max-drop 1.0

test:
	cd backend && ../$(PYTHON) -m pytest -v \
		tests/test_preflight_and_cache.py \
		tests/test_ast_guard_table.py \
		tests/test_header_coalesce.py \
		tests/test_recursive_profiler.py \
		tests/test_verifier_invariants.py \
		tests/test_zero_pii_hardening.py \
		tests/test_security_gates.py \
		tests/test_agent_pipeline.py \
		tests/test_redis_budget_and_cache.py \
		tests/test_sandbox_auth_and_limits.py \
		tests/test_sandbox_runner_service.py \
		tests/test_compose_profiles_and_smoke.py \
		tests/test_sandbox_helpers.py \
		tests/test_structured_llm_output.py \
		tests/test_eval_harness.py
