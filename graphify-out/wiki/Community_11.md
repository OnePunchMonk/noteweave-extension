# Community 11

> 28 nodes

## Key Concepts

- **database.py** (20 connections) — `backend/core/database.py`
- **get_pool()** (15 connections) — `backend/core/database.py`
- **_row_to_dict()** (9 connections) — `backend/core/database.py`
- **create_user_from_clerk()** (5 connections) — `backend/core/database.py`
- **get_user_by_id()** (5 connections) — `backend/core/database.py`
- **update_user()** (5 connections) — `backend/core/database.py`
- **verify_ext_token()** (5 connections) — `backend/core/database.py`
- **get_user_by_email()** (4 connections) — `backend/core/database.py`
- **create_ext_token()** (4 connections) — `backend/core/database.py`
- **get_usage_breakdown()** (4 connections) — `backend/core/database.py`
- **get_user_by_clerk_id()** (3 connections) — `backend/core/database.py`
- **_hash_token()** (3 connections) — `backend/core/database.py`
- **list_ext_tokens()** (3 connections) — `backend/core/database.py`
- **get_user_usage()** (3 connections) — `backend/core/database.py`
- **close_pool()** (2 connections) — `backend/core/database.py`
- **delete_user()** (2 connections) — `backend/core/database.py`
- **update_user_plan()** (2 connections) — `backend/core/database.py`
- **revoke_ext_token()** (2 connections) — `backend/core/database.py`
- **log_token_usage()** (2 connections) — `backend/core/database.py`
- **check_quota()** (2 connections) — `backend/core/database.py`
- **core/database.py — Async PostgreSQL client (asyncpg) for user management, ext to** (1 connections) — `backend/core/database.py`
- **Return (and lazily create) the global connection pool.** (1 connections) — `backend/core/database.py`
- **Shutdown the pool (call on app teardown).** (1 connections) — `backend/core/database.py`
- **Convert asyncpg Record to dict, stringifying UUIDs and datetimes for JSON.** (1 connections) — `backend/core/database.py`
- **Create or update a user from Clerk data. Handles duplicate emails gracefully.** (1 connections) — `backend/core/database.py`
- *... and 3 more nodes in this community*

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/core/database.py`

## Audit Trail

- EXTRACTED: 108 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*