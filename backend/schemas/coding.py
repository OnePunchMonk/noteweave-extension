from pydantic import BaseModel


class CodePlan(BaseModel):
    """Structured experiment plan returned before code generation."""
    objective: str          # one-sentence goal
    approach: str           # how to implement it
    expected_metrics: list[str]  # metric names to record
    files_to_create: list[str]   # e.g. ["run.py", "plot.py"]


class ExperimentIteration(BaseModel):
    """One iteration of the coding loop."""
    iteration: int
    code: str           # full Python script
    run_command: str    # e.g. "python run.py"
    improvements: str   # what changed vs previous iteration
