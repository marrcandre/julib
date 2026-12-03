import asyncio
import time

import httpx
import pytest

from library.book_http import BoundedReadError, bounded_get


class Body(httpx.AsyncByteStream):
    def __init__(self, slow=False):
        self.slow = slow
        self.chunks = 0
        self.closed = False

    async def __aiter__(self):
        for _ in range(10):
            self.chunks += 1
            if self.slow:
                await asyncio.sleep(1)
            yield b"x" * 65536

    async def aclose(self):
        self.closed = True


class BytesBody(httpx.AsyncByteStream):
    def __init__(self, value):
        self.value = value
        self.closed = False

    async def __aiter__(self):
        yield self.value

    async def aclose(self):
        self.closed = True


class DelayedBody(BytesBody):
    def __init__(self, value, delay=0.3):
        super().__init__(value)
        self.delay = delay

    async def __aiter__(self):
        await asyncio.sleep(self.delay)
        yield self.value


def transport(monkeypatch, body, headers=None, status=200):
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(status, stream=body, headers=headers or {})
            ),
            **kwargs,
        ),
    )


def test_oversized_stream_stops_before_full_body_is_downloaded(monkeypatch):
    body = Body()
    transport(monkeypatch, body)
    with pytest.raises(BoundedReadError):
        bounded_get(
            "https://covers.openlibrary.org/image",
            headers={},
            timeout=1,
            deadline=time.monotonic() + 1,
            max_bytes=70000,
        )
    assert body.closed and body.chunks == 2


def test_slow_trickle_is_cancelled_by_overall_deadline(monkeypatch):
    body = Body(slow=True)
    transport(monkeypatch, body)
    start = time.monotonic()
    with pytest.raises(BoundedReadError):
        bounded_get(
            "https://covers.openlibrary.org/image",
            headers={},
            timeout=4,
            deadline=start + 0.04,
            max_bytes=70000,
        )
    assert time.monotonic() - start < 0.4 and body.closed


def test_oversized_content_length_is_rejected_before_read(monkeypatch):
    body = Body()
    transport(monkeypatch, body, {"content-length": "9999999"})
    with pytest.raises(BoundedReadError):
        bounded_get(
            "https://covers.openlibrary.org/image",
            headers={},
            timeout=1,
            deadline=time.monotonic() + 1,
            max_bytes=100,
        )
    assert body.chunks == 0 and body.closed


def test_429_headers_are_returned_before_reading_or_validating_body(monkeypatch):
    body = Body()
    transport(
        monkeypatch,
        body,
        {"content-encoding": "gzip", "content-length": "9999999", "retry-after": "75"},
        status=429,
    )

    response = bounded_get(
        "https://openlibrary.org/api/books",
        headers={},
        timeout=1,
        deadline=time.monotonic() + 1,
        max_bytes=100,
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "75"
    assert body.chunks == 0 and body.closed


def test_small_json_429_body_is_preserved_with_retry_after(monkeypatch):
    body = BytesBody(b'{"error":{"code":429,"status":"RESOURCE_EXHAUSTED"}}')
    transport(monkeypatch, body, {"content-type": "application/json", "retry-after": "8"}, 429)

    response = bounded_get(
        "https://www.googleapis.com/books/v1/volumes",
        headers={},
        timeout=1,
        deadline=time.monotonic() + 1,
        max_bytes=100,
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "8"
    assert response.json()["error"]["status"] == "RESOURCE_EXHAUSTED"
    assert body.closed


def test_slow_optional_429_body_does_not_discard_received_retry_after(monkeypatch):
    body = DelayedBody(b'{"error":{"status":"RESOURCE_EXHAUSTED"}}', delay=0.45)
    transport(monkeypatch, body, {"content-type": "application/json", "retry-after": "9"}, 429)
    started = time.monotonic()

    response = bounded_get(
        "https://www.googleapis.com/books/v1/volumes",
        headers={},
        timeout=1,
        deadline=started + 0.5,
        max_bytes=100,
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "9"
    assert time.monotonic() - started < 0.5
