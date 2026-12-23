# shellcheck shell=bash disable=SC2034
# agent-queue settings for this project, sourced by bash.
# https://github.com/chrishavlin/agent-queue

REQUIRED_CMDS=(uv)

SETUP_CMD="(cd packages/spectra_inspector_server && uv sync --locked --group typing --group codegen)"
SETUP_CMD+=" && (cd packages/spectra_inspector && uv sync --locked)"

# Mirrors the checks in .github/workflows, plus pre-commit.
TEST_CMD="(cd packages/spectra_inspector_server"
TEST_CMD+=" && uv run --locked pytest -q --tb=short src"
TEST_CMD+=" && uv run --locked --group typing mypy src/*"
TEST_CMD+=" && uv run --locked --group codegen python ../../scripts/generate_frontend_models.py --check)"
TEST_CMD+=" && (cd packages/spectra_inspector && uv run --locked pytest -q --tb=short src)"
TEST_CMD+=" && uv run --project packages/spectra_inspector --locked pre-commit run --all-files"

# Added to the tools every agent gets (file tools, and git without push or branch changes).
EXTRA_ALLOWED_TOOLS=(
  "Bash(uv run *)" "Bash(uv sync*)" "Bash(uv add *)" "Bash(uv remove *)"
  "Bash(uv lock*)"
)

# The location of the EDAX data differs per machine: deny it in
# ~/.config/agent-queue/config.sh, not here.
DENY_PATHS=()

# Environment variables to hide from setup, the agent and the test gate.
UNSET_ENV=(
  SPECTRA_INSPECTOR_DATA_ROOT
  SPECTRA_INSPECTOR_HOST_DATA_ROOT
  SPECTRA_INSPECTOR_DERIVED_DATA_DIR
)
