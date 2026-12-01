"""Model-family options for bounded interactive requests."""

from google.genai import types


def interactive_retry():
    """Retry one transient failure; a quota limit must return to the caller immediately."""
    return types.HttpRetryOptions(
        attempts=2,
        initial_delay=0.5,
        max_delay=0.5,
        http_status_codes=[500, 502, 503],
    )


def interactive_thinking(model):
    if model.startswith("gemini-2.5-flash"):
        return types.ThinkingConfig(thinking_budget=0)
    if model.startswith("gemini-3"):
        return types.ThinkingConfig(thinking_level="LOW")
    return None
