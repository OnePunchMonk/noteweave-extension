from __future__ import annotations

import json
from typing import Any

SESSION_TTL = 86400
CLIENT_SIDE_TOOLS = {
    "write_file", "read_file", "list_files", "grep_file",
    "bash", "run_code", "run_bfts", "bfts_stop", "bfts_query",
}


def state_key(session_id: str) -> str:
    return f"session:{session_id}:state"


def pipeline_state_key(session_id: str) -> str:
    return f"session:{session_id}:pipeline_state"


def runtime_key(session_id: str) -> str:
    return f"session:{session_id}:runtime"


def buffer_key(session_id: str) -> str:
    return f"session:{session_id}:msg_buffer"


def active_key(session_id: str) -> str:
    return f"session:{session_id}:active"


def client_connected_key(session_id: str) -> str:
    return f"session:{session_id}:client_connected"


def obs_queue_key(session_id: str) -> str:
    return f"session:{session_id}:obs_queue"


def answer_queue_key(session_id: str) -> str:
    return f"session:{session_id}:answer_queue"


def job_key(session_id: str) -> str:
    return f"session:{session_id}:job_id"


def instance_session_key(user_id: str, instance_id: str) -> str:
    return f"user:{user_id}:instance:{instance_id}:session"


def default_runtime() -> dict[str, str]:
    return {
        "status": "connected",
        "current_agent": "",
        "pending_kind": "",
        "pending_question": "",
        "pending_tool": "",
        "pending_agent": "",
        "pending_args": "{}",
        "last_error": "",
    }


class SyncSessionStore:
    def __init__(self, redis_client: Any, session_id: str) -> None:
        self.redis = redis_client
        self.session_id = session_id

    def load_pipeline_state(self) -> dict:
        saved = self.redis.get(pipeline_state_key(self.session_id))
        return json.loads(saved) if saved else {}

    def load_state_meta(self) -> dict:
        return self.redis.hgetall(state_key(self.session_id))

    def save_pipeline_state(self, state: dict) -> None:
        self.redis.set(
            pipeline_state_key(self.session_id),
            json.dumps(state),
            ex=SESSION_TTL,
        )

    def update_runtime(self, **fields: Any) -> None:
        clean_fields = {key: ("" if value is None else str(value)) for key, value in fields.items()}
        if not clean_fields:
            return
        pipe = self.redis.pipeline()
        pipe.hset(runtime_key(self.session_id), mapping=clean_fields)
        pipe.expire(runtime_key(self.session_id), SESSION_TTL)
        pipe.execute()

    def set_pending(
        self,
        *,
        kind: str = "",
        question: str = "",
        tool: str = "",
        agent: str = "",
        args: dict | None = None,
    ) -> None:
        self.update_runtime(
            pending_kind=kind,
            pending_question=question,
            pending_tool=tool,
            pending_agent=agent,
            pending_args=json.dumps(args or {}),
        )

    def clear_pending(self) -> None:
        self.set_pending()

    def append_event(self, msg: dict, publish_live: bool = True) -> None:
        payload = json.dumps(msg)
        pipe = self.redis.pipeline()
        if publish_live:
            pipe.publish(f"channel:session:{self.session_id}", payload)
        pipe.rpush(buffer_key(self.session_id), payload)
        pipe.ltrim(buffer_key(self.session_id), -5000, -1)
        pipe.expire(buffer_key(self.session_id), SESSION_TTL)
        pipe.execute()

    def append_user_message(self, text: str, source: str) -> None:
        self.append_event({"type": "user_message", "text": text, "source": source}, publish_live=False)

    def is_client_connected(self) -> bool:
        return self.redis.exists(client_connected_key(self.session_id)) > 0


class AsyncSessionStore:
    def __init__(self, redis_client: Any, session_id: str) -> None:
        self.redis = redis_client
        self.session_id = session_id

    async def initialize_session(self, user: dict, workspace_path: str, workspace_summary: str) -> None:
        await self.redis.hset(state_key(self.session_id), mapping={
            "user_id": user.get("user_id", ""),
            "email": user.get("email", ""),
            "plan": user.get("plan", "free"),
            "workspace_path": workspace_path,
            "workspace_summary": workspace_summary,
        })
        await self.redis.expire(state_key(self.session_id), SESSION_TTL)
        await self.mark_client_connected()
        if not await self.redis.exists(runtime_key(self.session_id)):
            await self.redis.hset(runtime_key(self.session_id), mapping=default_runtime())
        await self.redis.expire(runtime_key(self.session_id), SESSION_TTL)

    async def mark_client_connected(self) -> None:
        await self.redis.set(client_connected_key(self.session_id), "1", ex=SESSION_TTL)

    async def set_workspace_meta(self, workspace_path: str | None = None, workspace_summary: str | None = None) -> None:
        mapping: dict[str, str] = {}
        if workspace_path is not None:
            mapping["workspace_path"] = workspace_path
        if workspace_summary is not None:
            mapping["workspace_summary"] = workspace_summary
        if mapping:
            await self.redis.hset(state_key(self.session_id), mapping=mapping)
            await self.redis.expire(state_key(self.session_id), SESSION_TTL)

    async def update_runtime(self, **fields: Any) -> None:
        clean_fields = {key: ("" if value is None else str(value)) for key, value in fields.items()}
        if not clean_fields:
            return
        await self.redis.hset(runtime_key(self.session_id), mapping=clean_fields)
        await self.redis.expire(runtime_key(self.session_id), SESSION_TTL)

    async def set_pending(
        self,
        *,
        kind: str = "",
        question: str = "",
        tool: str = "",
        agent: str = "",
        args: dict | None = None,
    ) -> None:
        await self.update_runtime(
            pending_kind=kind,
            pending_question=question,
            pending_tool=tool,
            pending_agent=agent,
            pending_args=json.dumps(args or {}),
        )

    async def clear_pending(self) -> None:
        await self.set_pending()

    async def append_user_message(self, text: str, source: str) -> None:
        payload = json.dumps({"type": "user_message", "text": text, "source": source})
        await self.redis.rpush(buffer_key(self.session_id), payload)
        await self.redis.ltrim(buffer_key(self.session_id), -5000, -1)
        await self.redis.expire(buffer_key(self.session_id), SESSION_TTL)

    async def has_buffered_history(self) -> bool:
        return await self.redis.exists(buffer_key(self.session_id)) > 0

    async def replay_history(self, ws: Any, last_index: int = 0) -> int:
        messages = await self.redis.lrange(buffer_key(self.session_id), last_index, -1)
        for msg in messages:
            await ws.send_text(msg)
        return last_index + len(messages)

    async def get_snapshot(self) -> dict:
        runtime = await self.redis.hgetall(runtime_key(self.session_id))
        history_count = await self.redis.llen(buffer_key(self.session_id))
        pipeline_active = await self.redis.exists(active_key(self.session_id)) > 0
        job_id = await self.redis.get(job_key(self.session_id))
        pending_kind = runtime.get("pending_kind", "")
        pending_input = None
        if pending_kind:
            pending_input = {
                "kind": pending_kind,
                "question": runtime.get("pending_question", ""),
                "tool": runtime.get("pending_tool", ""),
                "agent": runtime.get("pending_agent", ""),
                "args": json.loads(runtime.get("pending_args", "{}") or "{}"),
            }
        return {
            "type": "session_snapshot",
            "session_id": self.session_id,
            "status": runtime.get("status", "idle"),
            "current_agent": runtime.get("current_agent", ""),
            "pending_input": pending_input,
            "pipeline_active": pipeline_active,
            "history_count": history_count,
            "job_id": job_id or "",
            "last_error": runtime.get("last_error", ""),
        }

    async def is_pipeline_active(self) -> bool:
        return await self.redis.exists(active_key(self.session_id)) > 0

    async def get_active_job_id(self) -> str | None:
        return await self.redis.get(job_key(self.session_id))

    async def set_job_queued(self, job_id: str) -> None:
        await self.redis.set(job_key(self.session_id), job_id, ex=SESSION_TTL)
        await self.update_runtime(status="queued", job_id=job_id, last_error="")

    async def clear_job(self) -> None:
        await self.redis.delete(job_key(self.session_id))
        await self.redis.hdel(runtime_key(self.session_id), "job_id")

    async def bind_instance(self, user_id: str, instance_id: str) -> None:
        await self.redis.set(instance_session_key(user_id, instance_id), self.session_id, ex=SESSION_TTL)

    async def resolve_instance_session(self, user_id: str, instance_id: str) -> str | None:
        return await self.redis.get(instance_session_key(user_id, instance_id))

    async def push_observation(self, result: Any) -> None:
        if isinstance(result, dict):
            result = json.dumps(result)
        await self.redis.lpush(obs_queue_key(self.session_id), result)
        await self.update_runtime(status="running", last_error="")
        await self.clear_pending()

    async def push_answer(self, value: str) -> None:
        await self.redis.lpush(answer_queue_key(self.session_id), value)
        await self.update_runtime(status="running", last_error="")
        await self.clear_pending()

    async def disconnect_client(self, full: bool = False) -> None:
        await self.redis.delete(client_connected_key(self.session_id))
        if full:
            await self.redis.delete(
                state_key(self.session_id),
                pipeline_state_key(self.session_id),
                obs_queue_key(self.session_id),
                answer_queue_key(self.session_id),
                active_key(self.session_id),
                client_connected_key(self.session_id),
                buffer_key(self.session_id),
                runtime_key(self.session_id),
                job_key(self.session_id),
            )
