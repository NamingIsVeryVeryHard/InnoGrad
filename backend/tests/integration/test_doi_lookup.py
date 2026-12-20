from unittest.mock import patch

import httpx
from fastapi import FastAPI

AppEnv = tuple[FastAPI, dict[str, httpx.Client], dict[str, str]]
PATH = "/api/v1/doi-lookup"
DOI = "10.1038/nature12373"


def test_doi_lookup_requires_student_and_valid_doi(app_env: AppEnv):
    _, clients, _ = app_env
    anonymous = clients["student1"]
    anonymous.cookies.clear()
    with patch("app.submissions.doi_lookup.httpx.AsyncClient") as provider:
        assert anonymous.get(PATH, params={"doi": DOI}).status_code == 401
        assert clients["teacher"].get(PATH, params={"doi": DOI}).status_code == 403
        for value in (
            "",
            "10.123/a",
            "https://example.org/" + DOI,
            DOI + "?q=private",
            DOI + "#fragment",
            DOI + "/../other",
            DOI + "%2f",
            DOI + " title",
            DOI + "x" * 300,
        ):
            response = clients["student2"].get(PATH, params={"doi": value})
            assert response.status_code == 422
        provider.assert_not_called()


def test_crossref_request_and_nonblocking_failures(app_env: AppEnv):
    _, clients, _ = app_env
    requests: list[httpx.Request] = []
    responses = iter(
        [
            httpx.Response(
                200, json={"message": {"DOI": DOI, "title": ["Public title"]}}
            ),
            httpx.Response(302, headers={"Location": "https://example.org"}),
            httpx.Response(429),
            httpx.Response(200, content=b"invalid"),
            httpx.Response(
                200, json={"message": {"DOI": "10.1234/other", "title": ["Other"]}}
            ),
            httpx.Response(200, json={"message": {"DOI": DOI, "title": []}}),
            httpx.Response(
                200,
                content=b" " * 524288
                + b'{"message":{"DOI":"10.1038/nature12373","title":["Too large"]}}',
            ),
            httpx.ReadTimeout("timeout"),
        ]
    )

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    with patch(
        "httpx.AsyncHTTPTransport.handle_async_request",
        side_effect=handle,
    ):
        for title in ["Public title", *([None] * 7)]:
            result = clients["student2"].get(
                PATH, params={"doi": "https://doi.org/" + DOI}
            )
            assert result.status_code == 200
            assert result.json() == {"title": title}
    assert len(requests) == 8
    for request in requests:
        assert request.method == "GET"
        assert request.url == "https://api.crossref.org/works/" + DOI
        assert not request.content
        assert not {"cookie", "authorization", "x-csrf-token"}.intersection(
            request.headers
        )
