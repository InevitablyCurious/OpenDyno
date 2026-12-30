.PHONY: start stop run runs run-stop check providers models test test-fast test-file test-name test-slowest test-all

# Everything OpenDyno needs, then the board in your browser. Does only what isn't done yet.
start:
	@python3 scripts/start.py

# Ends the two services make start started.
stop:
	@python3 scripts/start.py --stop

# One run, all of them, stopping one, checking your tools, and what can be run: docs/run.md. Only what was
# typed after the command is handed on, never a setting that happens to be in the shell.
TYPED = $(foreach v,MODEL URL KEY CONTEXT OUTPUT PRICE_IN PRICE_OUT PRICE_CACHE_READ PRICE_CACHE_WRITE HARNESS HELPERS TOOLS LIMIT CHALLENGE PREVIEW RUN PROVIDER FIND JSON,$(if $(findstring command line,$(origin $(v))),'$(v)=$($(v))'))

run runs run-stop check providers models:
	@python3 scripts/run.py $@ $(TYPED)

test:
	@TIMESTAMP=$$(date +%Y%m%dT%H%M%S) && \
	mkdir -p runs && \
	.venv/bin/python -m pytest -v > runs/pytest-$$TIMESTAMP.log 2>&1; \
	CODE=$$?; \
	cp runs/pytest-$$TIMESTAMP.log runs/pytest-last.log; \
	cd runs && ls -1t pytest-*.log | tail -n +11 | xargs rm -f; \
	exit $$CODE

test-fast:
	@echo "Running fast tests only (skipping slow)..."
	@TIMESTAMP=$$(date +%Y%m%dT%H%M%S) && \
	mkdir -p runs && \
	.venv/bin/python -m pytest -v -m "not slow" > runs/pytest-$$TIMESTAMP.log 2>&1; \
	CODE=$$?; \
	cp runs/pytest-$$TIMESTAMP.log runs/pytest-last.log; \
	cd runs && ls -1t pytest-*.log | tail -n +11 | xargs rm -f; \
	exit $$CODE

test-file:
	@echo "Usage: make test-file FILE=tests/test_foo.py"
	@TIMESTAMP=$$(date +%Y%m%dT%H%M%S) && \
	mkdir -p runs && \
	.venv/bin/python -m pytest -v $(FILE) > runs/pytest-$$TIMESTAMP.log 2>&1; \
	CODE=$$?; \
	cp runs/pytest-$$TIMESTAMP.log runs/pytest-last.log; \
	cd runs && ls -1t pytest-*.log | tail -n +11 | xargs rm -f; \
	exit $$CODE

test-name:
	@echo "Usage: make test-name NAME=substring"
	@TIMESTAMP=$$(date +%Y%m%dT%H%M%S) && \
	mkdir -p runs && \
	.venv/bin/python -m pytest -v -k $(NAME) > runs/pytest-$$TIMESTAMP.log 2>&1; \
	CODE=$$?; \
	cp runs/pytest-$$TIMESTAMP.log runs/pytest-last.log; \
	cd runs && ls -1t pytest-*.log | tail -n +11 | xargs rm -f; \
	exit $$CODE

test-slowest:
	@TIMESTAMP=$$(date +%Y%m%dT%H%M%S) && \
	mkdir -p runs && \
	.venv/bin/python -m pytest -v --durations=10 > runs/pytest-$$TIMESTAMP.log 2>&1; \
	CODE=$$?; \
	cp runs/pytest-$$TIMESTAMP.log runs/pytest-last.log; \
	cd runs && ls -1t pytest-*.log | tail -n +11 | xargs rm -f; \
	exit $$CODE

test-all:
	@TIMESTAMP=$$(date +%Y%m%dT%H%M%S) && \
	mkdir -p runs && \
	.venv/bin/python -m pytest -v -m "" > runs/pytest-$$TIMESTAMP.log 2>&1; \
	CODE=$$?; \
	cp runs/pytest-$$TIMESTAMP.log runs/pytest-last.log; \
	cd runs && ls -1t pytest-*.log | tail -n +11 | xargs rm -f; \
	exit $$CODE
