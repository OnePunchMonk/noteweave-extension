import json
import os
import subprocess
import time
import urllib.parse
import warnings
from typing import Dict, List, Optional, Union

from services.ideation.tools.base_tool import BaseTool

# All fields we request from the S2 API
S2_FIELDS = (
    "title,authors,venue,year,abstract,citationCount,referenceCount,"
    "influentialCitationCount,isOpenAccess,openAccessPdf,fieldsOfStudy,"
    "publicationTypes,publicationDate,tldr,url,externalIds,citationStyles"
)


class SemanticScholarSearchTool(BaseTool):
    def __init__(
        self,
        name: str = "SearchSemanticScholar",
        description: str = (
            "Search for relevant academic papers using Semantic Scholar. "
            "Provide a search query to find papers with titles, abstracts, "
            "citation counts, TLDRs, open-access PDFs, and more."
        ),
        max_results: int = 10,
        api_key: Optional[str] = None,
    ):
        parameters = [
            {
                "name": "query",
                "type": "str",
                "description": "The search query to find relevant papers.",
            }
        ]
        super().__init__(name, description, parameters)
        self.max_results = max_results
        # If an explicit key is provided at construction time it takes precedence
        # over the environment variable — used for per-session BYOK support.
        # Otherwise we read lazily from env so dotenv loading order doesn't matter.
        self._s2_api_key_cached: str | None = api_key if api_key else None

    @property
    def S2_API_KEY(self) -> str | None:
        if self._s2_api_key_cached is None:
            self._s2_api_key_cached = os.getenv("S2_API_KEY") or ""
        return self._s2_api_key_cached or None

    def use_tool(self, **kwargs) -> Optional[str]:
        query = kwargs.get("query", "")
        papers = self.search_for_papers(query)
        if papers:
            return self.format_papers(papers)
        else:
            return "No papers found."

    def _parse_s2_response(self, raw: str) -> Optional[Dict]:
        """Parse S2 response, handling concatenated JSON from curl retries."""
        raw = raw.strip()
        if not raw:
            return None
        # Try direct parse first
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
        # Curl --retry can concatenate multiple JSON responses.
        # Find all top-level JSON objects and take the last one with "data".
        objects = []
        depth = 0
        start = None
        for i, ch in enumerate(raw):
            if ch == '{':
                if depth == 0:
                    start = i
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0 and start is not None:
                    try:
                        obj = json.loads(raw[start:i+1])
                        objects.append(obj)
                    except json.JSONDecodeError:
                        pass
                    start = None
        # Prefer the object that has "data" (actual results)
        for obj in reversed(objects):
            if "data" in obj:
                return obj
        # Fall back to last parsed object
        if objects:
            return objects[-1]
        print(f"[S2 JSON error] {raw[:300]}")
        return None

    @staticmethod
    def _truncate_query(query: str, max_words: int = 12) -> str:
        """
        S2 search works best with focused queries.
        Truncate very long queries to keep the most relevant keywords.
        """
        words = query.split()
        if len(words) <= max_words:
            return query
        truncated = " ".join(words[:max_words])
        print(f"[S2] Query truncated to {max_words} words: \"{truncated}\"")
        return truncated

    def search_for_papers(self, query: str, retries: int = 5) -> Optional[List[Dict]]:
        if not query:
            return None

        # S2 search works best with short focused queries
        query = self._truncate_query(query, max_words=12)

        params = urllib.parse.urlencode({
            "query": query,
            "limit": self.max_results,
            "fields": S2_FIELDS,
        })
        url = f"https://api.semanticscholar.org/graph/v1/paper/search?{params}"

        for attempt in range(retries):
            # S2 enforces 1 req/s cumulative across all endpoints
            time.sleep(1.1)

            cmd = ["curl", "-s", "--max-time", "30", url]
            if self.S2_API_KEY:
                cmd.extend(["-H", f"x-api-key: {self.S2_API_KEY}"])

            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                print(f"[S2 curl error] {result.stderr.strip()}")
                time.sleep(3 * (attempt + 1))
                continue

            data = self._parse_s2_response(result.stdout)
            if data is None:
                time.sleep(3 * (attempt + 1))
                continue

            if "message" in data:
                msg = data.get("message", "")
                code = str(data.get("code", ""))
                if "too many" in msg.lower() or code == "429":
                    # Without a valid key, back off longer — we share 1 req/s with everything
                    wait = 10 * (attempt + 1)
                    print(f"[S2] Rate limited (429), waiting {wait}s (attempt {attempt+1}/{retries})...")
                    time.sleep(wait)
                    continue
                if "forbidden" in msg.lower() or "unauthorized" in msg.lower() or code == "403":
                    print(f"[S2] Auth error — API key invalid/expired. Retrying without key...")
                    self._s2_api_key_cached = ""  # fall back to unauthenticated
                    time.sleep(5)
                    continue
                print(f"[S2 API error] {msg}")
                return None

            total = data.get("total", 0)
            if total == 0:
                print(f"[S2] No results for query: \"{query}\"")
                return None

            papers = data.get("data", [])
            # Sort by citation count descending
            papers.sort(key=lambda x: x.get("citationCount", 0), reverse=True)
            return papers

        print(f"[S2] Failed after {retries} attempts for query: \"{query}\"")
        return None

    def format_papers(self, papers: List[Dict]) -> str:
        paper_strings = []
        for i, paper in enumerate(papers):
            authors = ", ".join(
                a.get("name", "Unknown") for a in paper.get("authors", [])
            )
            venue = paper.get("venue", "")
            year = paper.get("year", "")
            citation_count = paper.get("citationCount", 0)
            ref_count = paper.get("referenceCount", 0)
            influential = paper.get("influentialCitationCount", 0)

            # TLDR
            tldr_obj = paper.get("tldr")
            tldr_text = tldr_obj.get("text", "") if isinstance(tldr_obj, dict) else ""

            # Fields of study
            fields = paper.get("fieldsOfStudy") or []
            fields_str = ", ".join(fields) if fields else ""

            # Open access PDF
            oa_pdf = paper.get("openAccessPdf")
            pdf_url = oa_pdf.get("url", "") if isinstance(oa_pdf, dict) else ""

            # Publication date
            pub_date = paper.get("publicationDate", "")

            # S2 URL
            s2_url = paper.get("url", "")

            lines = [
                f"{i + 1}: {paper.get('title', 'Unknown Title')}",
                f"   Authors: {authors}",
            ]
            if venue:
                lines.append(f"   Venue: {venue} ({year})")
            elif year:
                lines.append(f"   Year: {year}")
            if pub_date:
                lines.append(f"   Published: {pub_date}")
            lines.append(f"   Citations: {citation_count} (influential: {influential}) | References: {ref_count}")
            if fields_str:
                lines.append(f"   Fields: {fields_str}")
            if tldr_text:
                lines.append(f"   TLDR: {tldr_text}")
            else:
                abstract = paper.get("abstract", "")
                if abstract:
                    # Truncate long abstracts
                    if len(abstract) > 300:
                        abstract = abstract[:300] + "..."
                    lines.append(f"   Abstract: {abstract}")
            if pdf_url:
                lines.append(f"   PDF: {pdf_url}")
            if s2_url:
                lines.append(f"   URL: {s2_url}")

            paper_strings.append("\n".join(lines))

        return "\n\n".join(paper_strings)


    def download_pdfs(self, papers: List[Dict], download_dir: str, max_downloads: int = 5) -> List[str]:
        """
        Download open-access PDFs for papers that have them.
        Returns list of local file paths for successfully downloaded PDFs.
        """
        import re
        import hashlib
        import urllib.parse

        os.makedirs(download_dir, exist_ok=True)
        downloaded = []

        for paper in papers:
            if len(downloaded) >= max_downloads:
                break

            pdf_url = ""

            # 1. externalIds.ArXiv — most reliable open-access source
            ext_ids = paper.get("externalIds") or {}
            arxiv_id = ext_ids.get("ArXiv", "")
            if arxiv_id:
                pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"

            # 2. openAccessPdf.url from S2
            if not pdf_url:
                oa_pdf = paper.get("openAccessPdf")
                if isinstance(oa_pdf, dict):
                    pdf_url = oa_pdf.get("url", "")

            # 3. arXiv link in openAccessPdf.disclaimer
            if not pdf_url:
                oa_pdf = paper.get("openAccessPdf")
                disclaimer = oa_pdf.get("disclaimer", "") if isinstance(oa_pdf, dict) else ""
                if disclaimer:
                    arxiv_match = re.search(r'https?://arxiv\.org/abs/([0-9]+\.[0-9]+(?:v[0-9]+)?)', disclaimer)
                    if arxiv_match:
                        pdf_url = f"https://arxiv.org/pdf/{arxiv_match.group(1)}.pdf"

            if not pdf_url:
                continue

            title = paper.get("title", "unknown")
            safe_title = re.sub(r"[^a-zA-Z0-9]", "_", title)[:60]
            url_hash = hashlib.md5(pdf_url.encode()).hexdigest()[:8]
            filename = f"{safe_title}_{url_hash}.pdf"
            local_path = os.path.join(download_dir, filename)

            if os.path.exists(local_path):
                print(f"[S2] Cached: {filename}")
                downloaded.append(local_path)
                continue

            print(f"[S2] Downloading: {title[:60]}...")
            print(f"[S2]   url: {pdf_url}")
            cmd = [
                "curl", "-s", "-L", "--max-time", "120",
                "-o", local_path,
                pdf_url,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0 and os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
                print(f"[S2] Saved: {filename}")
                downloaded.append(local_path)
            else:
                size = os.path.getsize(local_path) if os.path.exists(local_path) else 0
                print(f"[S2] Failed to download: {title[:60]}")
                print(f"[S2]   returncode={result.returncode}, file_size={size}B")
                if result.stderr.strip():
                    print(f"[S2]   stderr: {result.stderr.strip()[:300]}")
                if os.path.exists(local_path):
                    os.remove(local_path)

        print(f"[S2] Downloaded {len(downloaded)}/{max_downloads} PDFs")
        return downloaded


def search_for_papers(
    query: str,
    result_limit: int = 10,
    api_key: Optional[str] = None,
) -> Union[None, List[Dict]]:
    """Standalone convenience function wrapping SemanticScholarSearchTool."""
    tool = SemanticScholarSearchTool(max_results=result_limit, api_key=api_key)
    return tool.search_for_papers(query)


def search_and_download_pdfs(
    query: str,
    download_dir: str,
    result_limit: int = 10,
    max_downloads: int = 5,
    api_key: Optional[str] = None,
) -> tuple:
    """Search S2, download open-access PDFs, return (papers, downloaded_paths)."""
    tool = SemanticScholarSearchTool(max_results=result_limit, api_key=api_key)
    papers = tool.search_for_papers(query)
    if not papers:
        return [], []
    downloaded = tool.download_pdfs(papers, download_dir, max_downloads=max_downloads)
    return papers, downloaded
