import httpx

from library import cover_lookup


def test_sandbox_legacy_cover_lookup_allows_openlibrary_and_blocks_google(settings, monkeypatch):
    settings.SANDBOX_MODE = True
    monkeypatch.setenv("GOOGLE_BOOKS_API_KEY", "configured-test-key")
    hosts = []

    def respond(request):
        hosts.append(request.url.host)
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert cover_lookup.lookup_cover(client, "", "Obra", ["Autora"]) == ""
        assert cover_lookup.usable(client, "https://books.googleusercontent.com/cover") == ""
    assert hosts == ["openlibrary.org"]
