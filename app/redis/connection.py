from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from app.config.onboarding_config import config


_redis_client: Redis | None = None


def create_redis_client() -> Redis:
    """Create a Redis client with the service's short timeout policy."""
    return Redis(
        host=config.redis_host,
        port=config.redis_port,
        decode_responses=True,
        socket_timeout=1,
        socket_connect_timeout=1,
        retry=Retry(NoBackoff(), retries=0),
    )


def get_redis_client() -> Redis:
    """Return the shared Redis client."""
    global _redis_client

    if _redis_client is None:
        _redis_client = create_redis_client()

    return _redis_client
