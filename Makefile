.PHONY: setup test lint format typecheck dev db-upgrade compose-up console demo scenarios schemas validate-recipes golden ci \
	fe-setup fe-test fe-lint fe-typecheck fe-build fe-ci api-types test-browser voice-dev models audio-fixtures voice-report \
	fw-test fw-build fw-vector sensors-dev audio-check

BACKEND := backend
UV := cd $(BACKEND) && uv run

setup:
	cd $(BACKEND) && uv sync
	cd frontend && npm ci
	-cd $(BACKEND) && uv run pre-commit install --config ../.pre-commit-config.yaml
	@echo "Downloading the voice models (speech recognition + the assistant's voice, a few hundred MB)..."
	$(MAKE) models

# Test the server side of voice step by step (packages, models, TTS, STT, WebSocket round trip).
# The microphone and speaker are tested in the browser at /audio-check.
audio-check:
	$(UV) python -m app.voice.audio_check --wav ../audio-check.wav

test:
	$(UV) pytest

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) lint-imports

format:
	$(UV) ruff format .
	$(UV) ruff check --fix .

typecheck:
	$(UV) mypy app tests

# API on :8000 (plain http, so non-Secure cookies) and the Vite dev server on :5173 (open this).
dev:
	cd $(BACKEND) && COOKIE_SECURE=0 uv run uvicorn app.api.main:app --reload --port 8000 & \
	cd frontend && npm run dev -- --port 5173; kill %1 2>/dev/null || true

db-upgrade:
	cd $(BACKEND) && uv run alembic upgrade head

# Production-like stack (PostgreSQL + app): http://localhost:8000
compose-up:
	docker compose up --build

console:
	$(UV) python -m app.console --recipe pancakes

demo:
	$(UV) python -m app.console --recipe pancakes --script ../data/console/pancakes.txt
	$(UV) python -m app.console --recipe chocolate_chip_cookies --script ../data/console/cookies.txt

scenarios:
	$(UV) python -m app.scenarios ../data/scenarios

schemas:
	$(UV) python ../scripts/export_schemas.py

validate-recipes:
	$(UV) python -m app.recipes.validate ../data/recipes/*.json

golden:
	$(UV) python ../scripts/make_golden.py

ci: lint typecheck test

# --- frontend (browser voice I/O) ---
FE := cd frontend &&

fe-setup:
	$(FE) npm ci

fe-test:
	$(FE) npm test

fe-lint:
	$(FE) npm run lint

fe-typecheck:
	$(FE) npm run typecheck

fe-build:
	$(FE) npm run build

fe-ci: fe-typecheck fe-lint fe-test fe-build

# Regenerate the typed API client from the backend's OpenAPI schema (CI checks it is current).
api-types:
	$(UV) python ../scripts/export_openapi.py
	$(FE) npx openapi-typescript src/app/api/openapi.json -o src/app/api/schema.d.ts

# Real Chromium with a fake microphone against a live server (needs fe-build).
test-browser: fe-build
	$(UV) pytest tests/browser -m browser

# Build the debug page and serve it with the API on http://localhost:8000/debug.html
voice-dev: fe-build
	$(UV) uvicorn app.api.main:app --host 127.0.0.1 --port 8000

# Download STT/TTS models into $SOUS_CHEF_MODELS (default ~/.cache/sous_chef/models).
models:
	$(UV) python ../scripts/fetch_models.py

# Regenerate the committed CC0 speech fixtures used by the VAD tests.
audio-fixtures:
	$(UV) python ../scripts/make_audio_fixtures.py

# Noise robustness + latency report -> docs/voice_report.md (needs `make models`; several minutes).
voice-report:
	$(UV) python ../scripts/noise_harness.py

# --- firmware (ESP32 scale) ---
FW_BUILD := firmware/.pio/native

# Native unit tests of the hardware-free core (plain g++, no PlatformIO needed).
fw-test:
	mkdir -p $(FW_BUILD)
	g++ -std=c++11 -Wall -Wextra -Werror -Ifirmware/lib/scale_core \
		firmware/test/test_scale_core.cpp -o $(FW_BUILD)/test_scale_core
	$(FW_BUILD)/test_scale_core
	$(FW_BUILD)/test_scale_core --vector | diff - data/fixtures/scale/firmware_lines.txt \
		|| (echo "protocol test vector changed: run make fw-vector and review"; exit 1)

# Regenerate the shared firmware/Python protocol test vector.
fw-vector:
	mkdir -p $(FW_BUILD) data/fixtures/scale
	g++ -std=c++11 -Wall -Wextra -Werror -Ifirmware/lib/scale_core \
		firmware/test/test_scale_core.cpp -o $(FW_BUILD)/test_scale_core
	$(FW_BUILD)/test_scale_core --vector > data/fixtures/scale/firmware_lines.txt

# Compile for the ESP32 (both sample-rate variants). Needs PlatformIO.
fw-build:
	pio run -d firmware

# --- sensor dashboard ---
# http://localhost:8000/sensors.html  (SIM=1: the cookie recipe on simulators; otherwise live
# hardware: SOUS_CHEF_SCALE_PORT=/dev/ttyUSB0|emulator, SOUS_CHEF_CAMERA=0|browser|none)
SIM ?= 1
sensors-dev: fe-build
	cd $(BACKEND) && SOUS_CHEF_SENSORS=$(if $(filter 1,$(SIM)),sim,live) \
		uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000
