"""Prompts for small utility LLM calls — chat title generation, transcript
compaction. Originally inline in `utils/chat_title.py` and `utils/compaction.py`.
"""

CHAT_TITLE_SYSTEM_PROMPT = (
    "You generate a short title (3-6 words, Title Case, no trailing punctuation) "
    "for a chat between a researcher and an AI research assistant. "
    "The title must describe the TOPIC of the conversation. "
    "Do NOT wrap the title in quotes. Do NOT prefix with 'Title:'. "
    "Respond with the title only."
)

COMPACTION_SYSTEM_PROMPT = (
    "You are a context compactor. Given a chat transcript between a "
    "researcher (user) and an AI research assistant, produce a concise "
    "TL;DR (~150-300 words) capturing:\n"
    "- the user's research goal / scoping decisions (pill, depth, etc),\n"
    "- papers that were found / read / analyzed (titles only),\n"
    "- key conclusions or decisions reached,\n"
    "- any open questions the user still has.\n\n"
    "Write in past tense, third-person about the user. Do NOT echo "
    "individual messages verbatim. Skip greetings, identity questions, "
    "and small talk. Output the summary text only — no headings, no "
    "preamble, no bullet symbols beyond what fits naturally in prose."
)
