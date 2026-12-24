"""The documented error envelope, tested for every refusal the gateway emits.

This is regression cover for a class of defect that happy-path tests cannot
see: a framework default leaking past the API's own error shape. An unrouted
path or a wrong method used to answer `{"detail": "Not Found"}`, and an
unhandled error answered `text/plain: Internal Server Error`, so a client that
branches on `error.type` (or simply calls `.json()`) got a parse error instead
of the gateway's answer. The contract tested here is the one README.md
documents.
"""
import httpx
import pytest

from llmgate.app import ApiError, ApiKey, create_app
from llmgate.providers import MockProvider
from llmgate.resilience import CircuitBreaker
from llmgate.router import Price, Route, Router

H = {"Authorization": "Bearer k"}
BODY = {"model": "m", "messages": [{"role": "user", "content": "hello there world"}]}


def make(keys=None, routes=None):
    routes = routes or [Route(MockProvider("a", ["m"], latency=0, token_delay=0),
                              breaker=CircuitBreaker(3, 5), price=Price(0.4, 1.2), timeout=10)]
    app = create_app(Router(routes), keys or {"k": ApiKey("tenant")})
    return app


def client(app):
    # raise_app_exceptions=False: an unhandled error must become a response,
    # which is exactly what this file checks.
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                             base_url="http://t")


def assert_envelope(r, status, typ):
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith("application/json"), r.headers["content-type"]
    j = r.json()
    assert set(j) == {"error"}, j
    assert set(j["error"]) == {"message", "type"}, j
    assert j["error"]["type"] == typ, j
    assert isinstance(j["error"]["message"], str) and j["error"]["message"], j
    # Every answer, error or not, carries the id a caller can quote in a report.
    assert r.headers.get("x-request-id")
    assert r.headers.get("x-content-type-options") == "nosniff"


async def test_unrouted_path_is_the_documented_envelope():
    async with client(make()) as c:
        assert_envelope(await c.get("/nope"), 404, "not_found")
        assert_envelope(await c.get("/v1/nope"), 404, "not_found")


async def test_wrong_method_is_the_documented_envelope():
    async with client(make()) as c:
        r = await c.get("/v1/chat/completions")
        assert_envelope(r, 405, "method_not_allowed")
        assert r.headers.get("allow") == "POST"  # the useful part of a 405 survives


async def test_unhandled_error_is_json_not_plain_text():
    app = make()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("kaboom")

    async with client(app) as c:
        r = await c.get("/boom")
        assert_envelope(r, 500, "gateway_error")
        assert "kaboom" not in r.text  # no internals in the response


async def test_auth_refusals_are_auth_error_with_a_challenge():
    async with client(make()) as c:
        for headers in ({}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer wrong"}):
            r = await c.get("/v1/models", headers=headers)
            assert_envelope(r, 401, "auth_error")
            assert r.headers.get("www-authenticate") == "Bearer"
        assert_envelope(await c.get("/admin/usage", headers=H), 401, "auth_error")
        assert_envelope(await c.get("/metrics", headers=H), 401, "auth_error")


async def test_unknown_model_is_model_not_found():
    async with client(make()) as c:
        assert_envelope(await c.post("/v1/chat/completions", json={**BODY, "model": "zz"}, headers=H),
                        404, "model_not_found")


@pytest.mark.parametrize("body", [
    {}, {"model": "m"}, {"model": "m", "messages": []},
    {"model": 7, "messages": [{"role": "user", "content": "x"}]},
    {"model": "m", "messages": [{"role": "user", "content": "x"}], "stream": "yes"},
])
async def test_malformed_requests_are_invalid_request(body):
    async with client(make()) as c:
        assert_envelope(await c.post("/v1/chat/completions", json=body, headers=H),
                        400, "invalid_request")


async def test_oversize_body_is_invalid_request_not_a_dropped_connection():
    async with client(make()) as c:
        r = await c.post("/v1/chat/completions", content=b"x" * 1_000_001,
                         headers={**H, "Content-Type": "application/json"})
        assert_envelope(r, 413, "invalid_request")


async def test_scope_refusal_keeps_its_own_type():
    """A scope refusal raised inside a handler (the embedded-token path) must
    not be flattened into the generic type by the shared handler."""
    app = make()

    @app.get("/scoped")
    async def scoped():
        raise ApiError(403, "insufficient_scope (missing llm:complete)", "insufficient_scope")

    async with client(app) as c:
        assert_envelope(await c.get("/scoped"), 403, "insufficient_scope")
        assert_envelope(await c.post("/v1/chat/completions", json=BODY,
                                     headers={"Authorization": "Bearer scoped-key"}),
                        401, "auth_error")  # unknown key, not the scope path


async def test_request_id_is_echoed_back():
    async with client(make()) as c:
        r = await c.get("/v1/models", headers={**H, "X-Request-ID": "abc123"})
        assert r.headers["x-request-id"] == "abc123"


async def test_models_lists_only_what_the_key_can_call():
    """A scoped key that is shown a model it will be refused for turns model
    discovery into a guaranteed 403."""
    keys = {"k": ApiKey("tenant"),
            "scoped": ApiKey("scoped", models=frozenset({"m"})),
            "empty": ApiKey("empty", models=frozenset({"not-served-here"}))}
    routes = [Route(MockProvider("a", ["m", "m-pro"], latency=0, token_delay=0),
                    breaker=CircuitBreaker(3, 5), timeout=10)]
    async with client(make(keys=keys, routes=routes)) as c:
        full = (await c.get("/v1/models", headers=H)).json()["data"]
        assert [d["id"] for d in full] == ["m", "m-pro"]
        scoped = (await c.get("/v1/models", headers={"Authorization": "Bearer scoped"})).json()["data"]
        assert [d["id"] for d in scoped] == ["m"]
        empty = (await c.get("/v1/models", headers={"Authorization": "Bearer empty"})).json()["data"]
        assert empty == []
        # the listed set and the callable set agree
        assert (await c.post("/v1/chat/completions", json={**BODY, "model": "m-pro"},
                             headers={"Authorization": "Bearer scoped"})).status_code == 403


async def test_stream_errors_still_use_the_envelope():
    """A stream that fails before the first chunk is a normal HTTP refusal, so
    it must answer in the envelope rather than an empty 200 body."""
    from llmgate.providers import MockProvider as MP
    routes = [Route(MP("a", ["m"], latency=0, token_delay=0, fail_rate=1.0, seed=3),
                    breaker=CircuitBreaker(3, 5), timeout=10)]
    async with client(make(routes=routes)) as c:
        r = await c.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=H)
        assert_envelope(r, 502, "gateway_error")
