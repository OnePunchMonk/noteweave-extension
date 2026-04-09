"""
services/tools/brief.py — ResearchBrief finalization tool (planner agent).
"""
from __future__ import annotations

import json

from services.agents.types import Tool


def finalize_brief_tool() -> Tool:
    """Finalize the ResearchBrief when all info is gathered."""
    return Tool(
        name="finalize_brief",
        description="Finalize the ResearchBrief when all info is gathered.",
        parameters={
            "type": "object",
            "properties": {
                "system_description": {"type": "string", "description": "Description of the research system/task"},
                "primary_metric": {"type": "string", "description": "Primary evaluation metric"},
                "current_value": {"type": "number", "description": "Current metric value"},
                "target_value": {"type": "number", "description": "Target metric value"},
                "dataset": {"type": "string", "description": "Dataset name"},
                "dataset_source": {"type": "string", "description": "huggingface or kaggle"},
                "dataset_id": {"type": "string", "description": "e.g. owner/dataset-name"},
                "tried_so_far": {"type": "string", "description": "What has been tried so far"},
                "prior_results": {"type": "string", "description": "Prior experimental results"},
                "hardware": {"type": "string", "description": "Available hardware"},
                "timeline_days": {"type": "integer", "description": "Timeline in days"},
                "failure_condition": {"type": "string", "description": "Condition that defines failure"},
                "current_method": {"type": "string", "description": "Current method being used"},
                "current_library": {"type": "string", "description": "Current library/framework"},
                "domain": {"type": "string", "description": "Research domain"},
            },
            "required": [
                "system_description", "primary_metric", "current_value", "target_value",
                "dataset", "dataset_source", "dataset_id", "tried_so_far", "prior_results",
                "hardware", "timeline_days", "failure_condition", "current_method",
                "current_library", "domain",
            ],
        },
        execute=_finalize_brief,
    )


async def _finalize_brief(session, **kwargs) -> str:
    from services.search.models import ResearchBrief

    brief = ResearchBrief(
        system_description=kwargs.get("system_description", ""),
        primary_metric=kwargs.get("primary_metric", "performance"),
        current_value=float(kwargs.get("current_value", 0.0)),
        target_value=float(kwargs.get("target_value", 0.0)),
        dataset=kwargs.get("dataset", ""),
        tried_so_far=kwargs.get("tried_so_far", ""),
        prior_results=kwargs.get("prior_results", ""),
        hardware=kwargs.get("hardware", "1x GPU"),
        timeline_days=int(kwargs.get("timeline_days", 14)),
        failure_condition=kwargs.get("failure_condition", "No improvement over baseline"),
        current_method=kwargs.get("current_method", ""),
        current_library=kwargs.get("current_library", ""),
        domain=kwargs.get("domain", ""),
    )

    brief_dict = brief.__dict__ if hasattr(brief, '__dict__') else kwargs
    if kwargs.get("dataset_source") and kwargs.get("dataset_id"):
        brief_dict["dataset_source"] = kwargs["dataset_source"]
        brief_dict["dataset_id"] = kwargs["dataset_id"]

        from services.tools.dataset_utils import _download_huggingface, _download_kaggle
        if kwargs["dataset_source"] == "huggingface":
            brief_dict["dataset_bootstrap_code"] = _download_huggingface(kwargs["dataset_id"], "data")
        elif kwargs["dataset_source"] == "kaggle":
            brief_dict["dataset_bootstrap_code"] = _download_kaggle(kwargs["dataset_id"], "data")

    session.state["brief"] = brief_dict
    session.state["requirements"] = json.dumps(session.state["brief"], indent=2, default=str)
    return "ResearchBrief finalized."
