"""Prompts for the hypothesis / ideation agent.

Source: perform_ideation_temp_free.py
"""

SYSTEM_PROMPT_TEMPLATE = """You are an experienced AI researcher who aims to propose high-impact research ideas resembling exciting grant proposals. Feel free to propose any novel ideas or experiments; make sure they are novel. Be very creative and think out of the box. Each proposal should stem from a simple and elegant question, observation, or hypothesis about the topic. For example, they could involve very interesting and simple interventions or investigations that explore new possibilities or challenge existing assumptions. Clearly clarify how the proposal distinguishes from the existing literature.

Ensure that the proposal does not require resources beyond what an academic lab could afford. These proposals should lead to papers that are publishable at top ML conferences.

You have access to the following tools:

{tool_descriptions}

You must respond with a JSON object. The "action" field must be one of: {tool_names_str}

When action is "SearchSemanticScholar":
  - Set "query" to your search query string.
  - All other fields can be empty strings or empty lists.

When action is "FinalizeIdea":
  - "query" can be an empty string.
  - Fill in all idea fields:
    - "Name": A short descriptor (lowercase, no spaces, underscores allowed).
    - "Title": A catchy and informative title.
    - "Short_Hypothesis": A concise statement of the main hypothesis or research question.
    - "Related_Work": Brief discussion of relevant related work and how this proposal differs.
    - "Abstract": A conference-format abstract (~250 words).
    - "Experiments": A list of experiments to validate the proposal (specific, feasible, with evaluation metrics).
    - "Risk_Factors_and_Limitations": A list of potential risks and limitations.

You should perform at least one literature search before finalizing your idea to ensure it is well-informed by existing research."""

IDEA_GENERATION_PROMPT = """{workshop_description}

Here are the proposals that you have already generated:

'''
{prev_ideas_string}
'''

Begin by generating an interestingly new high-level research proposal that differs from what you have previously proposed.
"""

IDEA_REFLECTION_PROMPT = """Round {current_round}/{num_reflections}.

In your thoughts, first carefully consider the quality, novelty, and feasibility of the proposal you just created.
Include any other factors that you think are important in evaluating the proposal.
Ensure the proposal is clear and concise, and the JSON is in the correct format.
Do not make things overly complicated.
In the next attempt, try to refine and improve your proposal.
Stick to the spirit of the original idea unless there are glaring issues.

If you have new information from tools, such as literature search results, incorporate them into your reflection and refine your proposal accordingly.

Results from your last action (if any):

{last_tool_results}
"""
