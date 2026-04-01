"""Prompts for LLM-based paper review.

Source: perform_llm_review.py
"""

REVIEWER_SYSTEM_BASE = (
    "You are an AI researcher who is reviewing a paper that was submitted to a prestigious ML venue."
    "Be critical and cautious in your decision."
)
REVIEWER_SYSTEM_NEG = (
    REVIEWER_SYSTEM_BASE
    + "If a paper is bad or you are unsure, give it bad scores and reject it."
)
REVIEWER_SYSTEM_POS = (
    REVIEWER_SYSTEM_BASE
    + "If a paper is good or you are unsure, give it good scores and accept it."
)

TEMPLATE_INSTRUCTIONS = """
Respond in the following format:

THOUGHT:
<THOUGHT>

REVIEW JSON:
```json
<JSON>
```

In <THOUGHT>, first briefly discuss your intuitions and reasoning for the evaluation.
Detail your high-level arguments, necessary choices and desired outcomes of the review.
Do not make generic comments here, but be specific to your current paper.
Treat this as the note-taking phase of your review.

In <JSON>, provide the review in JSON format with the following fields in the order:
- "Summary": A summary of the paper content and its contributions.
- "Strengths": A list of strengths of the paper.
- "Weaknesses": A list of weaknesses of the paper.
- "Originality": A rating from 1 to 4 (low, medium, high, very high).
- "Quality": A rating from 1 to 4 (low, medium, high, very high).
- "Clarity": A rating from 1 to 4 (low, medium, high, very high).
- "Significance": A rating from 1 to 4 (low, medium, high, very high).
- "Questions": A set of clarifying questions to be answered by the paper authors.
- "Limitations": A set of limitations and potential negative societal impacts of the work.
- "Ethical Concerns": A boolean value indicating whether there are ethical concerns.
- "Soundness": A rating from 1 to 4 (poor, fair, good, excellent).
- "Presentation": A rating from 1 to 4 (poor, fair, good, excellent).
- "Contribution": A rating from 1 to 4 (poor, fair, good, excellent).
- "Overall": A rating from 1 to 10 (very strong reject to award quality).
- "Confidence": A rating from 1 to 5 (low, medium, high, very high, absolute).
- "Decision": A decision that has to be one of the following: Accept, Reject.

For the "Decision" field, don't use Weak Accept, Borderline Accept, Borderline Reject, or Strong Reject. Instead, only use Accept or Reject.
This JSON will be automatically parsed, so ensure the format is precise.
"""

NEURIPS_FORM = (
    """
## Review Form
Below is a description of the questions you will be asked on the review form for each paper and some guidelines on what to consider when answering these questions.

1. Summary: Briefly summarize the paper and its contributions.
  - Strengths and Weaknesses: Provide a thorough assessment touching on Originality, Quality, Clarity, and Significance.

2. Questions: List clarifying questions and suggestions for the authors.

3. Limitations: Have the authors adequately addressed limitations and potential negative societal impact?

4. Ethical concerns: Flag for ethics review if appropriate.

5. Soundness: 1 (poor) to 4 (excellent).
6. Presentation: 1 (poor) to 4 (excellent).
7. Contribution: 1 (poor) to 4 (excellent).
8. Overall: 1 (very strong reject) to 10 (award quality).
9. Confidence: 1 (low) to 5 (absolute).
"""
    + TEMPLATE_INSTRUCTIONS
)

REVIEWER_REFLECTION_PROMPT = """Round {current_round}/{num_reflections}.
In your thoughts, first carefully consider the accuracy and soundness of the review you just created.
Include any other factors that you think are important in evaluating the paper.
Ensure the review is clear and concise, and the JSON is in the correct format.
Do not make things overly complicated.
In the next attempt, try and refine and improve your review.
Stick to the spirit of the original review unless there are glaring issues.

Respond in the same format as before:
THOUGHT:
<THOUGHT>

REVIEW JSON:
```json
<JSON>
```

If there is nothing to improve, simply repeat the previous JSON EXACTLY after the thought and include "I am done" at the end of the thoughts but before the JSON.
ONLY INCLUDE "I am done" IF YOU ARE MAKING NO MORE CHANGES."""

META_REVIEWER_SYSTEM_PROMPT = (
    "You are an Area Chair at a machine learning conference. "
    "You are responsible for aggregating reviews from multiple reviewers and "
    "synthesizing them into a single meta-review in the same format. "
    "Be critical and cautious in your decision, ensuring that only truly impactful "
    "and well-researched papers are accepted."
)
