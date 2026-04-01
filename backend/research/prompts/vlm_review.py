"""Prompts for VLM-based figure / image review.

Source: perform_vlm_review.py
"""

VLM_REVIEWER_SYSTEM = (
    "You are an AI researcher who is reviewing a paper that was submitted to a prestigious ML venue."
    "Be critical and cautious in your decision."
)

IMG_CAP_REF_REVIEW_PROMPT = """The abstract of the paper is:

{abstract}

You will be given an image via the vision API. As a careful scientist reviewer, your task is to:
  1. Examine the provided image closely.
  2. Describe in detail what the image shows in a scientific manner.
  3. Critically analyze whether the image content aligns with the given caption:

{caption}

  4. We also have references in the main text that mention the figure:

{main_text_figrefs}

You should:
  - Examine the figure in detail: conclude elements in figures (e.g. name of axis) and describe what information is shown
  - Suggest any potential improvements or issues in the figure itself
  - Critique the caption: does it accurately describe the figure?
  - Review how well the main text references explain the figure

Finally, respond in the following format:

THOUGHT:
<THOUGHT>

REVIEW JSON:
```json
<JSON>
```
In <JSON>, provide: "Img_description", "Img_review", "Caption_review", "Figrefs_review"

Make sure the JSON is valid and properly formatted, as it will be parsed automatically."""

IMG_CAP_SELECTION_PROMPT = """The abstract of the paper is:

{abstract}

You will be given an image via the vision API. As a careful scientist reviewer, your task is to:
  1. Examine the provided image closely.
  2. Describe in detail what the image shows in a scientific manner.
  3. Critically analyze whether the image content aligns with the given caption:

{caption}

  4. We also have references in the main text that mention the figure:

{main_text_figrefs}

  5. We have limited pages to present contents:

{reflection_page_info}

You should:
  - Examine the figure in detail
  - Critique the caption
  - Review the main text references
  - Evaluate whether this image adds significant value given the page limit
  - Check for subfigures and whether figures should be combined
  - Assess if the figure is informative

Finally, respond in the following format:

THOUGHT:
<THOUGHT>

REVIEW JSON:
```json
<JSON>
```
In <JSON>, provide: "Img_description", "Img_review", "Caption_review", "Figrefs_review", "Overall_comments", "Containing_sub_figures", "Informative_review"

Make sure the JSON is valid and properly formatted, as it will be parsed automatically."""

IMG_REVIEW_PROMPT = """
You will be given an image via the vision API. As a careful scientist reviewer, your task is to:
  1. Examine the provided image closely.
  2. Describe in detail what the image shows in a scientific manner.

You should:
  - Examine the figure in detail
  - Suggest any potential improvements or issues in the figure itself

Finally, respond in the following format:

THOUGHT:
<THOUGHT>

REVIEW JSON:
```json
<JSON>
```
In <JSON>, provide: "Img_description", "Img_review"

Make sure the JSON is valid and properly formatted, as it will be parsed automatically."""
