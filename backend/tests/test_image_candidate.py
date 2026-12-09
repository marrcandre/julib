import hashlib

import httpx
import pytest

from library import providers

JPEG = b"\xff\xd8\xff" + b"j" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 100
WEBP = b"RIFF" + (b"\x00\x00\x00\x00") + b"WEBP" + b"w" * 100


@pytest.mark.parametrize(
    "url",
    [
        "http://covers.openlibrary.org/b/id/1-L.jpg",
        "https://user:password@covers.openlibrary.org/b/id/1-L.jpg",
        "https://covers.openlibrary.org:444/b/id/1-L.jpg",
        "https://127.0.0.1/private.jpg",
        "https://res.cloudinary.com/julib/cover.jpg",
        "https://covers.openlibrary.org/b/id/1-L.jpg?token=secret",
        "https://covers.openlibrary.org/b/id/1-L.jpg?signature=secret",
        "https://covers.openlibrary.org/b/id/1-L.jpg?client_secret=secret",
        "https://covers.openlibrary.org/b/id/1-L.jpg?X-Amz-Security-Token=secret",
        "https://covers.openlibrary.org/" + "x" * 1000,
    ],
)
def test_image_candidate_rejects_unsafe_urls_before_transport(monkeypatch, url):
    calls = []
    monkeypatch.setattr(providers, "bounded_get", lambda *args, **kwargs: calls.append(args[0]))

    result = providers.Lookup().image_candidate(url)

    assert result is None
    assert calls == []


@pytest.mark.parametrize(
    ("content_type", "content", "expected"),
    [
        ("image/jpeg", JPEG, "image/jpeg"),
        ("image/png", PNG, "image/png"),
        ("image/webp", WEBP, "image/webp"),
    ],
)
def test_image_candidate_checks_signature_and_returns_digest(
    monkeypatch, content_type, content, expected
):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs["max_bytes"]))
        return httpx.Response(
            200,
            content=content,
            headers={"content-type": content_type},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", get)
    first = providers.Lookup().image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg")
    second = providers.Lookup().image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg")

    assert first is not None and second is not None
    assert first.content_type == expected
    assert first.sha256 == hashlib.sha256(content).hexdigest()
    assert first.url.startswith("https://covers.openlibrary.org/")
    assert len(calls) == 2
    assert all(max_bytes == 5 * 1024 * 1024 for _, max_bytes in calls)


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        ("image/jpeg", b"not-jpeg" * 20),
        ("image/gif", b"GIF89a" + b"x" * 100),
        ("application/octet-stream", JPEG),
        ("image/png", PNG[:30]),
        ("image/jpeg", JPEG * 51_000),
    ],
)
def test_image_candidate_rejects_wrong_format_or_size(monkeypatch, content_type, content):
    def get(url, **kwargs):
        return httpx.Response(
            200,
            content=content,
            headers={"content-type": content_type},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", get)
    assert providers.Lookup().image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg") is None


def test_image_candidate_validates_every_redirect_and_reserves_each_get(monkeypatch):
    calls = []

    class Controls:
        def reserve_http(self, nonce, sequence, host, **kwargs):
            calls.append(("reserve", sequence, host))
            return True

        def record_response(self, nonce, sequence, host, status_code, **kwargs):
            calls.append(("response", sequence, host, status_code))

    def get(url, **kwargs):
        calls.append(("get", url))
        if url.startswith("https://covers.openlibrary.org/"):
            return httpx.Response(
                302,
                headers={"location": "https://images.mercadoeditorial.org/cover.jpg"},
                request=httpx.Request("GET", url),
            )
        if url.startswith("https://images.mercadoeditorial.org/"):
            return httpx.Response(
                302,
                headers={"location": "https://cdn.mercadoeditorial.org/cover.jpg"},
                request=httpx.Request("GET", url),
            )
        return httpx.Response(
            200,
            content=JPEG,
            headers={"content-type": "image/jpeg"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", get)
    lookup = providers.Lookup(controls=Controls())

    result = lookup.image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg")

    assert result is not None
    assert result.url == "https://cdn.mercadoeditorial.org/cover.jpg"
    assert [entry[0] for entry in calls].count("get") == 3
    assert [entry[0] for entry in calls].count("reserve") == 3
    assert [entry[0] for entry in calls].count("response") == 3


def test_image_candidate_rejects_redirect_to_cloudinary_or_after_three_hops(monkeypatch):
    calls = []

    def cloudinary(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            302,
            headers={"location": "https://res.cloudinary.com/julib/cover.jpg"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", cloudinary)
    assert providers.Lookup().image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg") is None
    assert len(calls) == 1

    calls.clear()

    def redirect_forever(url, **kwargs):
        calls.append(url)
        host = "images.mercadoeditorial.org" if len(calls) % 2 else "cdn.mercadoeditorial.org"
        return httpx.Response(
            302,
            headers={"location": f"https://{host}/cover.jpg"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", redirect_forever)
    assert providers.Lookup().image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg") is None
    assert len(calls) == 4


def test_image_candidate_respects_the_existing_monotonic_deadline(monkeypatch):
    now = [0.0]
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        now[0] = 19.0
        return httpx.Response(
            200,
            content=JPEG,
            headers={"content-type": "image/jpeg"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", get)
    lookup = providers.Lookup(clock=lambda: now[0])

    assert lookup.image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg") is None
    assert len(calls) == 1


def test_image_candidate_records_429_and_retry_after(monkeypatch):
    records = []

    class Controls:
        def reserve_http(self, nonce, sequence, host, **kwargs):
            records.append(("reserve", sequence, host))
            return True

        def record_response(
            self, nonce, sequence, host, status_code, *, retry_after=None, **kwargs
        ):
            records.append(("response", sequence, host, status_code, retry_after))

    def get(url, **kwargs):
        return httpx.Response(
            429,
            headers={"Retry-After": "13"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(providers, "bounded_get", get)
    lookup = providers.Lookup(controls=Controls())

    assert lookup.image_candidate("https://covers.openlibrary.org/b/id/1-L.jpg") is None
    assert lookup.request_events[0]["outcome"] == "http_429"
    assert lookup.request_events[0]["retry_after_seconds"] == 13
    assert records[-1] == ("response", 1, "covers.openlibrary.org", 429, 13)
