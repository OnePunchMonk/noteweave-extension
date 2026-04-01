import argparse
import json
import os
import os.path as osp
import traceback
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel

from noteweave.llm import (
    AVAILABLE_LLMS,
    create_client,
    get_structured_response_from_llm,
)
from noteweave.prompts.ideation import (
    SYSTEM_PROMPT_TEMPLATE,
    IDEA_GENERATION_PROMPT,
    IDEA_REFLECTION_PROMPT,
)


# ── Pydantic schema for agent action dispatch ────────────────────────────────

class AgentAction(BaseModel):
    """Flat action model for the ideation agent.

    The LLM must set `action` to one of the available tool names.
    - SearchSemanticScholar: set `query`, leave idea fields empty.
    - FinalizeIdea: fill in all idea fields, leave `query` empty.
    """
    action: Literal["SearchSemanticScholar", "FinalizeIdea"]
    query: str = ""
    Name: str = ""
    Title: str = ""
    Short_Hypothesis: str = ""
    Related_Work: str = ""
    Abstract: str = ""
    Experiments: List[str] = []
    Risk_Factors_and_Limitations: List[str] = []


# ── Pydantic schema for a finalized idea (kept for backward compat) ──────────

class IdeaOutput(BaseModel):
    Name: str
    Title: str
    Short_Hypothesis: str
    Related_Work: str
    Abstract: str
    Experiments: List[str]
    Risk_Factors_and_Limitations: List[str]


from noteweave.tools.semantic_scholar import SemanticScholarSearchTool
from noteweave.tools.base_tool import BaseTool

# Create tool instances
semantic_scholar_tool = SemanticScholarSearchTool()

# Define tools at the top of the file
tools = [
    semantic_scholar_tool,
    {
        "name": "FinalizeIdea",
        "description": """Finalize your idea by providing the idea details.

The idea fields are: Name, Title, Short_Hypothesis, Related_Work, Abstract, Experiments, Risk_Factors_and_Limitations.""",
    },
]

# Create a tools dictionary for easy lookup
tools_dict = {tool.name: tool for tool in tools if isinstance(tool, BaseTool)}

# Create a string with the tool descriptions
tool_descriptions = "\n\n".join(
    (
        f"- **{tool.name}**: {tool.description}"
        if isinstance(tool, BaseTool)
        else f"- **{tool['name']}**: {tool['description']}"
    )
    for tool in tools
)

# Extract tool names for the prompt
tool_names = [
    f'"{tool.name}"' if isinstance(tool, BaseTool) else f'"{tool["name"]}"'
    for tool in tools
]
tool_names_str = ", ".join(tool_names)

system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
    tool_descriptions=tool_descriptions,
    tool_names_str=tool_names_str,
)


def _run_extractor_on_pdfs(pdf_paths: List[str], output_dir: str) -> str:
    """Run extractor on downloaded PDFs concurrently and return combined analysis text."""
    try:
        from noteweave.extractor.main import run_extractor_on_pdfs_async
        import asyncio
    except ImportError:
        print("[extractor] Could not import extractor module, skipping.")
        return ""

    print(f"\n[extractor] Analyzing {len(pdf_paths)} papers concurrently ...")

    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                results = pool.submit(
                    asyncio.run, run_extractor_on_pdfs_async(pdf_paths, output_dir)
                ).result()
        else:
            results = asyncio.run(run_extractor_on_pdfs_async(pdf_paths, output_dir))
    except Exception as e:
        print(f"[extractor] Concurrent extraction failed: {e}")
        traceback.print_exc()
        return ""

    analyses = []
    for result in results:
        if result and result.get("analysis"):
            paper_name = osp.splitext(osp.basename(result["meta"]["source"]))[0]
            analyses.append(
                f"\n{'='*60}\n"
                f"DEEP ANALYSIS: {paper_name}\n"
                f"{'='*60}\n"
                f"{result['analysis']}"
            )
            print(f"[extractor] Analysis complete: {result['meta'].get('analysis_words', 0)} words")

    if analyses:
        return "\n\n".join(analyses)
    return ""


def generate_temp_free_idea(
    idea_fname: str,
    client: Any,
    model: str,
    workshop_description: str,
    max_num_generations: int = 20,
    num_reflections: int = 5,
    reload_ideas: bool = True,
    verbose: bool = False,
    use_extractor: bool = False,
    s2_api_key: Optional[str] = None,
) -> List[Dict]:
    # Use a session-scoped S2 tool so a per-session api_key is isolated to this
    # call and never touches os.environ or the module-level global instance.
    _s2_tool = SemanticScholarSearchTool(api_key=s2_api_key or None)

    idea_str_archive = []
    # load ideas from file
    if reload_ideas and osp.exists(idea_fname):
        with open(idea_fname, "r") as f:
            idea_str_content = json.load(f)
            for idea in idea_str_content:
                idea_str_archive.append(json.dumps(idea))
            print(f"Loaded {len(idea_str_archive)} ideas from {idea_fname}")
    else:
        print(f"No ideas found in {idea_fname}. Starting from scratch.")

    for gen_idx in range(max_num_generations):
        print()
        print(f"Generating proposal {gen_idx + 1}/{max_num_generations}")
        try:
            prev_ideas_string = "\n\n".join(idea_str_archive)

            last_tool_results = ""
            idea_finalized = False
            msg_history = []

            for reflection_round in range(num_reflections):
                if reflection_round == 0:
                    prompt_text = IDEA_GENERATION_PROMPT.format(
                        workshop_description=workshop_description,
                        prev_ideas_string=prev_ideas_string,
                    )
                else:
                    prompt_text = IDEA_REFLECTION_PROMPT.format(
                        current_round=reflection_round + 1,
                        num_reflections=num_reflections,
                        last_tool_results=last_tool_results or "No new results.",
                    )

                print(f"\n{'='*60}")
                print(f"[Idea {gen_idx+1}/{max_num_generations}] Reflection round {reflection_round+1}/{num_reflections}")
                if verbose:
                    print(f"\n--- PROMPT SENT ---\n{prompt_text}\n-------------------")

                # Use structured output — Ollama constrains JSON to match AgentAction schema
                print(f"[Calling {model} with Pydantic schema...]\n", flush=True)
                try:
                    action_obj, msg_history = get_structured_response_from_llm(
                        prompt=prompt_text,
                        model=model,
                        response_model=AgentAction,
                        system_message=system_prompt,
                        msg_history=msg_history,
                        temperature=0.7,
                    )
                except Exception as e:
                    print(f"[Structured output failed: {e}]")
                    traceback.print_exc()
                    break

                print(f"Action: {action_obj.action}")
                if verbose:
                    print(f"Full response: {action_obj.model_dump_json(indent=2)}")

                # Dispatch based on action
                if action_obj.action == "SearchSemanticScholar":
                    query = action_obj.query.strip()
                    if not query:
                        print("[No query provided, skipping search]")
                        last_tool_results = "Error: empty search query."
                        continue

                    print(f"[Searching Semantic Scholar: \"{query}\"]", flush=True)
                    try:
                        # Single search — reuse papers for both formatting and extractor
                        papers = _s2_tool.search_for_papers(query)
                        if papers:
                            result = _s2_tool.format_papers(papers)
                        else:
                            result = "No papers found."
                        last_tool_results = result
                        if verbose:
                            print(f"--- TOOL RESULT ---\n{result}\n-------------------")
                        else:
                            print(f"[Search result: {str(result)[:200]}{'...' if len(str(result)) > 200 else ''}]")

                        # If extractor is enabled, download PDFs and run deep analysis
                        if use_extractor and papers:
                            print("[extractor] Downloading and analyzing papers...")
                            base_dir = osp.dirname(idea_fname) or "."
                            download_dir = osp.join(base_dir, "pdf_downloads")
                            extractor_output_dir = osp.join(base_dir, "extractor_output")
                            downloaded = _s2_tool.download_pdfs(
                                papers, download_dir, max_downloads=3
                            )
                            if downloaded:
                                extractor_analysis = _run_extractor_on_pdfs(
                                    downloaded, extractor_output_dir
                                )
                                if extractor_analysis:
                                    last_tool_results += (
                                        "\n\n--- DEEP PAPER ANALYSES (from extractor) ---\n"
                                        + extractor_analysis
                                    )
                                    print(f"[extractor] Added deep analysis for {len(downloaded)} papers")
                    except Exception as e:
                        last_tool_results = f"Error searching: {str(e)}"
                        print(f"[Search error: {e}]")

                elif action_obj.action == "FinalizeIdea":
                    idea = {
                        "Name": action_obj.Name,
                        "Title": action_obj.Title,
                        "Short Hypothesis": action_obj.Short_Hypothesis,
                        "Related Work": action_obj.Related_Work,
                        "Abstract": action_obj.Abstract,
                        "Experiments": action_obj.Experiments,
                        "Risk Factors and Limitations": action_obj.Risk_Factors_and_Limitations,
                    }

                    # Validate that key fields are non-empty
                    if not idea["Title"] or not idea["Abstract"]:
                        print("[FinalizeIdea called but Title or Abstract is empty — requesting refinement]")
                        last_tool_results = "Error: Title and Abstract must be non-empty. Please try again."
                        continue

                    idea_str_archive.append(json.dumps(idea))
                    print(f"\n>>> Proposal finalized: \"{idea['Title']}\"")
                    if verbose:
                        print(json.dumps(idea, indent=2))
                    idea_finalized = True
                    break

            if idea_finalized:
                continue  # Move to the next idea

        except Exception as e:
            print("Failed to generate proposal:")
            traceback.print_exc()
            continue

    # Save ideas
    ideas = [json.loads(idea_str) for idea_str in idea_str_archive]

    with open(idea_fname, "w") as f:
        json.dump(ideas, f, indent=4)
    print(f"Stored {len(ideas)} ideas in {idea_fname}")
    return ideas


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Generate NoteWeave research proposals - template free"
    )
    parser.add_argument(
        "--model",
        type=str,
        default="ollama/glm-4.7-flash:latest",
        choices=AVAILABLE_LLMS,
        help="Model to use for ideation.",
    )
    parser.add_argument(
        "--max-num-generations",
        type=int,
        default=1,
        help="Maximum number of proposal generations.",
    )
    parser.add_argument(
        "--workshop-file",
        type=str,
        default="noteweave/ideas/i_cant_believe_its_not_better.md",
        help="Path to the workshop description file.",
    )
    parser.add_argument(
        "--num-reflections",
        type=int,
        default=5,
        help="Number of reflection rounds per proposal.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print full prompts and raw LLM responses for debugging.",
    )
    parser.add_argument(
        "--use-extractor",
        action="store_true",
        help="Download and deeply analyze papers with the extractor pipeline.",
    )
    args = parser.parse_args()

    # Create the LLM client
    client, client_model = create_client(args.model)

    with open(args.workshop_file, "r") as f:
        workshop_description = f.read()
    print(f"Using workshop description from {args.workshop_file} for idea generation.")
    if args.verbose:
        print(f"Workshop description:\n{workshop_description}")

    # Create output filename by replacing .md extension with .json
    idea_fname = args.workshop_file.replace(".md", ".json")
    print(f"Starting idea generation -> output: {idea_fname}")
    print(f"Model: {client_model} | Generations: {args.max_num_generations} | Reflections: {args.num_reflections}")
    print(f"Verbose: {args.verbose}\n")
    ideas = generate_temp_free_idea(
        idea_fname=idea_fname,
        client=client,
        model=client_model,
        workshop_description=workshop_description,
        max_num_generations=args.max_num_generations,
        num_reflections=args.num_reflections,
        verbose=args.verbose,
        use_extractor=args.use_extractor,
    )
    print(f"\nDone. {args.workshop_file} generated {len(ideas)} ideas -> {idea_fname}")
