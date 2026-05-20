import json
import redis.asyncio as aioredis
from typing import Any, Optional
from config import get_settings
from utils import get_logger

logger = get_logger(__name__)
settings = get_settings()

_pool: Optional[aioredis.Redis] = None


async def get_redis() -> aioredis.Redis:
    global _pool
    if _pool is None:
        _pool = aioredis.from_url(settings.redis_url, decode_responses=True)
    return _pool


async def set_case_state(case_id: str, state: dict, ttl: int = 86400) -> None:
    r = await get_redis()
    await r.setex(f"case:{case_id}:state", ttl, json.dumps(state))


async def get_case_state(case_id: str) -> Optional[dict]:
    r = await get_redis()
    raw = await r.get(f"case:{case_id}:state")
    return json.loads(raw) if raw else None


async def set_conversation_history(phone: str, history: list, ttl: int = 3600) -> None:
    r = await get_redis()
    await r.setex(f"sms:history:{phone}", ttl, json.dumps(history))


async def get_conversation_history(phone: str) -> list:
    r = await get_redis()
    raw = await r.get(f"sms:history:{phone}")
    return json.loads(raw) if raw else []


async def cache_legal_result(query_hash: str, result: Any, ttl: int = 3600 * 24) -> None:
    r = await get_redis()
    await r.setex(f"legal:cache:{query_hash}", ttl, json.dumps(result))


async def get_cached_legal_result(query_hash: str) -> Optional[Any]:
    r = await get_redis()
    raw = await r.get(f"legal:cache:{query_hash}")
    return json.loads(raw) if raw else None


async def publish_case_event(case_id: str, event: dict) -> None:
    r = await get_redis()
    await r.publish(f"case_events:{case_id}", json.dumps(event))


async def enqueue_task(queue: str, task: dict) -> None:
    r = await get_redis()
    await r.lpush(queue, json.dumps(task))


async def dequeue_task(queue: str) -> Optional[dict]:
    r = await get_redis()
    raw = await r.rpop(queue)
    return json.loads(raw) if raw else None
