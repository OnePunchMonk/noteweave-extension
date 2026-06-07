window.PROJECT_ORDER = [
  'hybrid-search',
  'exploration-agents',
  'incident-alert',
  'fusion-search',
  'document-intake',
  'paper-chat',
  'crowd-density',
  'research-agent',
  'draft-analysis',
  'write-workspace'
];

window.PROJECTS = {
  'hybrid-search': {
    title: 'Hybrid search',
    category: 'AI for research',
    video: 'implementation/output/hybrid_search_real.mp4',
    summary: 'For finding relevant papers when keyword queries miss semantically related work and embedding search alone loses exact terminology. Fuses Elasticsearch BM25 with Qdrant ANN retrieval (MiniLM-L6-v2) via reciprocal rank fusion over a 3M-paper arXiv index, returning one merged ranked list.',
    stackItems: [
      { id: 'elasticsearch', label: 'Elasticsearch' },
      { id: 'qdrant', label: 'Qdrant' },
      { id: 'huggingface', label: 'Hugging Face' },
      { id: 'python', label: 'Python' }
    ]
  },
  'exploration-agents': {
    title: 'Exploration agents',
    category: 'AI for research',
    link: 'https://marketplace.visualstudio.com/items?itemName=noteweave.noteweave',
    video: 'implementation/output/noteweave_clips/exploration_agents_clip.mp4',
    summary: 'For researchers who want to explore a topic without leaving the editor. A LangGraph agent inside VS Code decomposes the query, retrieves PDFs from the workspace library, runs a two-pass section critique, and returns a structured reading summary in-place.',
    stackItems: [
      { label: 'LangGraph' },
      { label: 'VS Code' },
      { id: 'python', label: 'Python' },
      { label: 'FastAPI' }
    ]
  },
  'incident-alert': {
    title: 'Incident alert',
    category: 'AI for security',
    video: 'implementation/output/violence_real.mp4',
    summary: 'For security teams that need automated violence detection on existing CCTV without routing footage to a cloud API. On-prem pipeline: YOLOv8-pose skeleton tracking per frame, short-clip classifier for movement patterns, confidence-scored alert overlay on the live feed.',
    stackItems: [
      { id: 'opencv', label: 'OpenCV' },
      { id: 'ultralytics', label: 'Ultralytics' },
      { id: 'tensorflow', label: 'TensorFlow' },
      { label: 'Streamlit' }
    ]
  },
  'fusion-search': {
    title: 'Multi-source literature search',
    category: 'AI for research',
    link: 'https://www.resxiv.com',
    video: 'implementation/output/resxiv_clips/fusion_search_clip.mp4',
    summary: 'For analysts who need to sweep multiple academic databases in one query instead of running separate searches per provider. Federated gateway across 11 sources, including arXiv, OpenAlex, PubMed, bioRxiv, Europe PMC and others, with title/DOI deduplication and SSE-streamed results importable into the shared library.',
    stackItems: [
      { label: 'FastAPI' },
      { id: 'python', label: 'Python' },
      { id: 'arxiv', label: 'arXiv' },
      { label: 'OpenAlex' }
    ]
  },
  'document-intake': {
    title: 'Document intake',
    category: 'AI for enterprise',
    video: 'implementation/output/ocr_real.mp4',
    summary: 'For ingesting large mixed-format PDF collections into a searchable index. Routes born-digital pages through PyMuPDF layout extraction and scanned pages through Docling OCR, producing structured text with line-level bounding boxes for downstream search and audit.',
    stackItems: [
      { label: 'PyMuPDF' },
      { label: 'Docling' },
      { id: 'python', label: 'Python' }
    ]
  },
  'paper-chat': {
    title: 'Semantic paper chat',
    category: 'AI for research',
    link: 'https://www.resxiv.com',
    video: 'implementation/output/resxiv_clips/paper_chat_clip.mp4',
    summary: 'For getting cited, verifiable answers from a paper library rather than hallucinated summaries. Indexes the project corpus in Qdrant (BGE-small, 6k-token chunks), retrieves top-k passages per question, and streams answers where every claim must cite chunk ID and page number.',
    stackItems: [
      { id: 'qdrant', label: 'Qdrant' },
      { id: 'huggingface', label: 'Hugging Face' },
      { label: 'OpenAI' },
      { label: 'FastAPI' },
      { id: 'python', label: 'Python' }
    ]
  },
  'crowd-density': {
    title: 'Crowd density',
    category: 'AI for security',
    video: 'implementation/output/csrnet_real_readable.mp4',
    summary: 'For monitoring occupancy and crowd build-up from standard CCTV without adding new sensors. CSRNet density regression produces per-frame headcounts and a heatmap overlay directly on existing pedestrian footage.',
    stackItems: [
      { id: 'pytorch', label: 'PyTorch' },
      { id: 'onnx', label: 'ONNX' },
      { id: 'opencv', label: 'OpenCV' },
      { id: 'python', label: 'Python' }
    ]
  },
  'research-agent': {
    title: 'Research agent',
    category: 'AI for research',
    link: 'https://www.resxiv.com',
    video: 'implementation/output/resxiv_clips/research_agent_clip.mp4',
    summary: 'For quickly mapping an unfamiliar research area before committing time to a deep read. A LangGraph agent routes a plain-language brief through fusion search and OpenAlex enrichment, then streams a structured report covering foundations, methodological landscape, open problems, and next steps.',
    stackItems: [
      { label: 'LangGraph' },
      { label: 'FastAPI' },
      { id: 'elasticsearch', label: 'Elasticsearch' },
      { label: 'OpenAlex' },
      { id: 'python', label: 'Python' }
    ]
  },
  'draft-analysis': {
    title: 'Paper and draft analysis',
    category: 'AI for research',
    link: 'https://www.resxiv.com',
    video: 'implementation/output/resxiv_clips/draft_analysis_clip.mp4',
    summary: 'For catching methodological gaps, unsupported claims, and missing citations in a draft before it goes to reviewers. Full PDF ingest, two-pass LLM critique with OpenAlex citation verification, and a structured risk report with a go/no-go recommendation.',
    stackItems: [
      { label: 'PyMuPDF' },
      { label: 'Docling' },
      { label: 'OpenAlex' },
      { label: 'LLMs' },
      { label: 'FastAPI' },
      { id: 'python', label: 'Python' }
    ]
  },
  'write-workspace': {
    title: 'Collaborative write workspace',
    category: 'AI for enterprise',
    link: 'https://www.resxiv.com',
    video: 'implementation/output/resxiv_clips/write_workspace_clip.mp4',
    summary: 'For research teams that need shared notes, LaTeX output, and a paper library in one place. TipTap editor synced to the project corpus, one-click LaTeX export, in-browser pdflatex compile, and role-based access with version history.',
    stackItems: [
      { label: 'TipTap' },
      { label: 'PostgreSQL' },
      { label: 'WebSockets' },
      { id: 'python', label: 'Python' }
    ]
  }
};
