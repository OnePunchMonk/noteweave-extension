"""Re-export from the centralized prompt registry.

All prompt text now lives in `services.agents.prompts.ideation`. This shim
preserves the historical import path.
"""

from services.agents.prompts.ideation import (  # noqa: F401
    SYSTEM_PROMPT_TEMPLATE,
    IDEA_GENERATION_PROMPT,
    IDEA_REFLECTION_PROMPT,
)
