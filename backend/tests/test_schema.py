from library.api import api


def test_openapi_exposes_typed_catalog_contract():
    schema = api.get_openapi_schema()
    response = schema["paths"]["/api/v1/books"]["get"]["responses"][200]["content"][
        "application/json"
    ]["schema"]
    assert "$ref" in response
    assert "BookOut" in schema["components"]["schemas"]


def test_openapi_exposes_search_candidates_as_a_typed_list():
    schema = api.get_openapi_schema()
    responses = schema["paths"]["/api/v1/search"]["get"]["responses"]
    response = responses.get("200", responses.get(200))
    assert response is not None, responses
    response = response["content"]["application/json"]["schema"]

    assert response["type"] == "array"
    assert response["items"]["$ref"].endswith("/SearchCandidateOut")
    candidate = schema["components"]["schemas"]["SearchCandidateOut"]
    assert {"title", "authors", "isbn", "source", "source_id", "provenance"} <= set(
        candidate["properties"]
    )
    enriched = schema["paths"]["/api/v1/search/enrich"]["post"]["responses"]
    response = enriched.get("200", enriched.get(200))
    assert response is not None, enriched
    assert response["content"]["application/json"]["schema"]["$ref"].endswith("/SearchCandidateOut")


def test_openapi_documents_enrichment_contracts_and_retry_after():
    schema = api.get_openapi_schema()
    operations = {
        ("/api/v1/books/enrichment/catalog", "get"),
        ("/api/v1/books/{pk}/enrichment/editions", "post"),
        ("/api/v1/books/{pk}/enrichment/preview", "post"),
        ("/api/v1/books/{pk}/enrichment/apply", "post"),
    }
    assert operations <= {
        (path, method) for path, methods in schema["paths"].items() for method in methods
    }
    for path, method in operations - {("/api/v1/books/enrichment/catalog", "get")}:
        responses = schema["paths"][path][method]["responses"]
        for status in ("200", "429"):
            response = responses.get(status, responses.get(int(status)))
            assert response is not None
            assert response["headers"]["Retry-After"]["schema"] == {
                "type": "integer",
                "minimum": 1,
            }
