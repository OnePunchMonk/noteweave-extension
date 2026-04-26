# Community 12

> 41 nodes

## Key Concepts

- **NoteweaveClient** (22 connections) — `frontend/cli/noteweave_cli/client.py`
- **BftsRunner** (19 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **._send_to_process()** (5 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **.run_pipeline()** (5 connections) — `frontend/cli/noteweave_cli/client.py`
- **.start()** (4 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **._process_stdout()** (4 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **._handle_llm_request()** (4 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **._drain()** (4 connections) — `frontend/cli/noteweave_cli/client.py`
- **._handle()** (4 connections) — `frontend/cli/noteweave_cli/client.py`
- **bfts_runner.py** (3 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **.ensure_installed()** (3 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **.send_stop()** (3 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **.send_query()** (3 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **.send_ws()** (3 connections) — `frontend/cli/noteweave_cli/client.py`
- **._scan_workspace()** (3 connections) — `frontend/cli/noteweave_cli/client.py`
- **._read_stderr()** (2 connections) — `frontend/cli/noteweave_cli/bfts_runner.py`
- **client.py** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **.chat()** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **client.py — HTTP + WebSocket client to the Noteweave server.  HTTP for: auth, he** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **Client that talks to the Noteweave server via HTTP + WS.** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **Chat via SSE streaming — renders response as formatted markdown.** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **Send a message and handle the full ReACT agent loop.** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **Process server messages until done/error.** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **Handle one server message. Returns True if pipeline is done.** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- **Scan local workspace and build summary for the server.** (2 connections) — `frontend/cli/noteweave_cli/client.py`
- *... and 16 more nodes in this community*

## Relationships

- [[Community 2]] (9 shared connections)

## Source Files

- `frontend/cli/noteweave_cli/bfts_runner.py`
- `frontend/cli/noteweave_cli/client.py`

## Audit Trail

- EXTRACTED: 100 (80%)
- INFERRED: 25 (20%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*