PYTHON ?= .venv/bin/python
ACTIONLINT ?= $(shell go env GOPATH)/bin/actionlint
SHA ?=
OUT ?= /tmp/hiroba-scaffold

.PHONY: setup lint unit test-negative test-chart-package test-release-please test-scaffold test-stack-contract test-chart-contract render-scaffold
setup:
	python3 -m venv .venv
	.venv/bin/pip install --disable-pip-version-check -r requirements-dev.txt

lint:
	$(ACTIONLINT) .github/workflows/*.yml
	$(PYTHON) -m yamllint -c .yamllint.yaml .github/workflows scaffold/.github/workflows
	find scripts scaffold/packages scaffold/tests -type f -name '*.sh' -print0 | xargs -0 shellcheck
	$(PYTHON) scripts/check-workflow-pins.py --root .
	$(PYTHON) scripts/check-workflow-pins.py --root scaffold
	$(PYTHON) -c 'import json,pathlib,jsonschema; [jsonschema.validators.validator_for(s).check_schema(s) for p in pathlib.Path("schemas").glob("*.json") for s in [json.loads(p.read_text())]]; print("JSON Schemas valid")'

unit:
	$(PYTHON) -m unittest discover -s tests/unit -p 'test_*.py'

test-release-please:
	$(PYTHON) -m unittest discover -s tests/contract -p 'test_*.py'

test-negative:
	$(PYTHON) -m unittest discover -s tests/integration -p 'test_*.py'

test-chart-package:
	$(PYTHON) -m unittest tests.unit.test_chart_package tests.integration.test_chart_package_filesystems

test-scaffold:
	$(PYTHON) scripts/validate-repository.py --root scaffold --registry tests/fixtures/app-registry.yaml
	$(PYTHON) scripts/build-indexes.py --root scaffold --check
	$(PYTHON) scripts/sync-release-please-config.py --root scaffold --check
	$(PYTHON) scripts/render-observability.py --root scaffold --check

test-stack-contract:
	$(PYTHON) -m unittest tests.unit.test_stack_testing tests.unit.test_stack_lifecycle_script

test-chart-contract:
	$(PYTHON) -m unittest tests.unit.test_chart_package tests.unit.test_chart_test_config tests.unit.test_chart_lifecycle_generation tests.unit.test_chart_lifecycle_script tests.unit.test_chart_lifecycle_fixtures

render-scaffold:
	@test -n "$(SHA)" || (echo 'SHA is required' >&2; exit 2)
	scripts/render-scaffold.sh --source scaffold --out "$(OUT)" --sha "$(SHA)"
	$(PYTHON) scripts/check-workflow-pins.py --root "$(OUT)" --require-rendered
