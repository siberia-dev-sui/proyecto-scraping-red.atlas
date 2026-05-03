import asyncio
import functools
import logging
import logging.handlers
import random
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Tuple, Type


def setup_logging(level: str = "INFO", log_file: str = "scraper.log") -> None:
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)-7s] %(name)s — %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)

    fh = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    # Silence noisy third-party loggers
    for noisy in ("playwright", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def retry_async(
    max_retries: int = 3,
    backoff_base: float = 2.0,
    backoff_max: float = 30.0,
    jitter: float = 1.0,
    reraise_on: Tuple[Type[Exception], ...] = (),
):
    """
    Exponential-backoff retry decorator for async functions.

    reraise_on: exception types that should NOT be retried (propagate immediately).
    Adds uniform jitter to prevent thundering herd when multiple workers fail together.
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            logger = logging.getLogger(func.__module__)
            last_exc: Exception = RuntimeError("unreachable")

            for attempt in range(max_retries + 1):
                try:
                    return await func(*args, **kwargs)
                except reraise_on as exc:
                    raise exc
                except Exception as exc:
                    last_exc = exc
                    if attempt == max_retries:
                        logger.error(
                            "%s failed after %d retries: %s",
                            func.__qualname__,
                            max_retries,
                            exc,
                        )
                        raise
                    wait = min(backoff_base**attempt, backoff_max) + random.uniform(
                        0, jitter
                    )
                    logger.warning(
                        "%s attempt %d/%d failed: %s — retrying in %.1fs",
                        func.__qualname__,
                        attempt + 1,
                        max_retries,
                        exc,
                        wait,
                    )
                    await asyncio.sleep(wait)

            raise last_exc  # unreachable but satisfies type checker

        return wrapper

    return decorator


async def human_delay(min_s: float = 2.0, max_s: float = 4.5) -> None:
    await asyncio.sleep(random.uniform(min_s, max_s))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
