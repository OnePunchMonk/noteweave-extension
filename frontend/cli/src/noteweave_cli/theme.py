"""Brand colors and rich theme — matches the VS Code extension's style.css."""
from rich.theme import Theme

PRIMARY = "#A85B43"      # terracotta
PRIMARY_LT = "#C77761"
PRIMARY_DK = "#7E4232"
ROSEMARY = "#6B7F58"
SURFACE = "#1F1A17"
TEXT = "#EDE3D8"
MUTED = "#9A8C7F"
CREAM = "#F4E9DA"
SUCCESS = "#7FA563"
ERROR = "#C5564A"
CYAN = "#5FA8A0"
YELLOW = "#D9A441"
BLUE = "#6B86A5"

NW_THEME = Theme({
    "nw.primary": PRIMARY,
    "nw.primary.light": PRIMARY_LT,
    "nw.primary.dark": PRIMARY_DK,
    "nw.rosemary": ROSEMARY,
    "nw.text": TEXT,
    "nw.muted": MUTED,
    "nw.cream": CREAM,
    "nw.success": SUCCESS,
    "nw.error": ERROR,
    "nw.warning": YELLOW,
    "nw.info": BLUE,
    "agent.orchestrator": PRIMARY,
    "agent.scoping": YELLOW,
    "agent.exploration": ROSEMARY,
    "agent.coding": BLUE,
    "agent.draft": CYAN,
    "agent.reviewer": "#B86BA0",
    "agent.system": MUTED,
})


AGENT_LABEL = {
    "orchestrator": "orchestrator",
    "scoping": "scoping",
    "exploration": "exploration",
    "coding": "coding",
    "draft": "draft",
    "reviewer": "reviewer",
    "system": "system",
}


def agent_style(agent: str) -> str:
    return f"agent.{agent}" if agent in AGENT_LABEL else "nw.primary"
