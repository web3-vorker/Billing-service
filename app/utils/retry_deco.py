import asyncio
import inspect
import random
from collections.abc import Awaitable, Callable
from functools import wraps

import httpx

from app.utils.logger import logger

RetryCallback = Callable[[float, Exception], Awaitable[None] | None]


def retry_on_exception(
    attempts: int = 3,
    base_delay: float = 1.0,
    backoff_factor: float = 2.0,
    *,
    on_retry: RetryCallback | None = None,
    retry_exceptions: tuple[type[Exception], ...] = (),
):
    """
    Retry async operations and optionally report the delay before each retry.
    """
    caught_exceptions = (
        httpx.TimeoutException,
        httpx.ConnectError,
        httpx.RemoteProtocolError,
    ) + retry_exceptions

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            async def retry_or_raise(
                exc: Exception,
                delay: float,
                attempt: int,
            ) -> None:
                if on_retry is not None:
                    callback_result = on_retry(delay, exc)
                    if inspect.isawaitable(callback_result):
                        await callback_result

                if attempt == attempts - 1:
                    raise exc

                logger.info(
                    "Attempt %s failed. Retrying in %.2f seconds...",
                    attempt + 1,
                    delay,
                )
                await asyncio.sleep(delay)

            for attempt in range(attempts):
                try:
                    return await func(*args, **kwargs)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in {502, 503, 504}:
                        delay = base_delay * (backoff_factor ** attempt) + random.uniform(0, 0.2)
                    elif exc.response.status_code == 429:
                        retry_after = exc.response.headers.get("Retry-After")
                        if retry_after:
                            try:
                                retry_delay = float(retry_after)
                            except ValueError:
                                retry_delay = base_delay * (backoff_factor ** attempt)
                            delay = retry_delay + random.uniform(0, 0.2)
                        else:
                            delay = base_delay * (backoff_factor ** attempt) + random.uniform(0, 0.2)
                    else:
                        raise
                    await retry_or_raise(exc, delay, attempt)
                except caught_exceptions as exc:
                    delay = base_delay * (backoff_factor ** attempt) + random.uniform(0, 0.2)
                    await retry_or_raise(exc, delay, attempt)

        return wrapper
    return decorator