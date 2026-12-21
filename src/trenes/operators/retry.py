import httpx

ATTEMPTS = 3
TIMEOUT = httpx.Timeout(14, connect=6)
LEGACY_TIMEOUT = httpx.Timeout(9, connect=5)
BACKOFF = (0.4, 1.2)


def delay(attempt: int) -> float:
    return BACKOFF[min(attempt, len(BACKOFF) - 1)]
