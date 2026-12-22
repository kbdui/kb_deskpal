"""Shared defaults for the workspace and bounded tool loop."""

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
DEFAULT_WORKSPACE_BYTES = MAX_DOCUMENT_BYTES

DEFAULT_TOOL_STEPS = 32
MAX_TOOL_ROUNDS = 32
TOOL_LOOP_SECONDS = 600
# One initial decision and up to one follow-up per round, including retries.
MAX_PLANNING_CALLS = (MAX_TOOL_ROUNDS + 1) * 3


def model_call_limit(purpose: str) -> int:
    return {"planning": MAX_PLANNING_CALLS, "memory_evaluation": 3, "plugin_expression": 8}.get(purpose, 1)
