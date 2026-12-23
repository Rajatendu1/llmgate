"""The public demo stats endpoint behind the landing-page dashboard: aggregated
totals and breaker states, no per-key data, no secrets - plus the short
server-side cache that keeps concurrent viewers from multiplying store reads."""
import httpx
import pytest

from llmgate.demo_app import app

H = {"Authorization": "Bearer demo-key"}
BODY = {"model": "gpt-sim", "messages": [{"role": "user", "content": "hello there world"}]}


@pytest.fixture(autouse=True)
def _fresh_stats():
    app.state.demo_stats_cache = None
    yield
    app.state.demo_stats_cache = None


def c():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_stats_shape_and_no_per_key_data():
    r = await c().get("/demo/stats")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["metering"] in ("memory", "redis")
    assert j["cache_ttl_s"] > 0
    assert set(j["totals"]) == {"requests", "ok", "rate_limited", "scope_denied",
                                "errors", "other",
                                "prompt_tokens", "completion_tokens", "cost_usd"}
    names = [p["name"] for p in j["providers"]]
    assert names == ["sim-a", "sim-b"]  # priority order
    assert all(p["breaker"] in ("closed", "half_open", "open") for p in j["providers"])
    # public by design: no per-key rows, and no key name or secret appears anywhere
    assert "keys" not in j
    assert "demo-key" not in r.text and "admin-key" not in r.text and '"demo"' not in r.text


async def test_stats_reflect_real_traffic_and_cost():
    cl = c()
    before = (await cl.get("/demo/stats")).json()["totals"]
    assert (await cl.post("/v1/chat/completions", json=BODY, headers=H)).status_code == 200
    app.state.demo_stats_cache = None  # a fresh poll after the cache window
    after = (await cl.get("/demo/stats")).json()["totals"]
    assert after["requests"] == before["requests"] + 1
    assert after["ok"] == before["ok"] + 1
    # 3 prompt + 5 completion tokens at sim-a's simulated 0.40/1.20 per 1M
    assert abs((after["cost_usd"] - before["cost_usd"]) - (3 * 0.40 + 5 * 1.20) / 1e6) < 1e-12


async def test_stats_reports_failover_to_the_backup():
    """With the primary down, per-provider counters show the backup serving."""
    from llmgate.demo_app import a as sim_a
    sim_a.down = True
    try:
        cl = c()
        assert (await cl.post("/v1/chat/completions", json=BODY, headers=H)).status_code == 200
        app.state.demo_stats_cache = None
        j = (await cl.get("/demo/stats")).json()
        sim_b = next(p for p in j["providers"] if p["name"] == "sim-b")
        assert sim_b["ok"] >= 1
    finally:
        sim_a.down = False


async def test_stats_cache_serves_repeat_polls_without_rereading(monkeypatch):
    """Polls inside the cache window share one store read; the window expires."""
    calls = 0
    meter = app.state.meter
    real = meter.snapshot

    def counting():
        nonlocal calls
        calls += 1
        return real()

    monkeypatch.setattr(meter, "snapshot", counting)
    cl = c()
    j1 = (await cl.get("/demo/stats")).json()
    j2 = (await cl.get("/demo/stats")).json()
    assert calls == 1 and j1 == j2
    app.state.demo_stats_cache = None
    await cl.get("/demo/stats")
    assert calls == 2


async def test_totals_account_for_every_outcome():
    """The dashboard's buckets must add up to its request count. A scope
    refusal used to increment "requests" and land in no bucket at all, so the
    page showed more requests than outcomes and looked like it had lost rows."""
    cl = c()
    before = (await cl.get("/demo/stats")).json()["totals"]
    assert (await cl.post("/v1/chat/completions", json=BODY, headers=H)).status_code == 200
    app.state.demo_stats_cache = None
    j = (await cl.get("/demo/stats")).json()["totals"]
    assert j["requests"] == before["requests"] + 1
    assert j["requests"] == (j["ok"] + j["rate_limited"] + j["scope_denied"]
                             + j["errors"] + j["other"])


async def test_scope_denied_is_counted_not_dropped():
    """The status that used to vanish: a key refused by its model scope."""
    import json as _json

    from llmgate.app import ApiKey, create_app
    from llmgate.demo_stats import stats_payload
    from llmgate.providers import MockProvider
    from llmgate.resilience import CircuitBreaker
    from llmgate.router import Route, Router

    routes = [Route(MockProvider("a", ["m"], latency=0, token_delay=0),
                    breaker=CircuitBreaker(3, 5), timeout=10)]
    scoped = create_app(Router(routes), {"s": ApiKey("scoped", models=frozenset({"other"}))})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=scoped), base_url="http://t") as cl:
        r = await cl.post("/v1/chat/completions", json={"model": "m", "messages": [
            {"role": "user", "content": "hi"}]}, headers={"Authorization": "Bearer s"})
        assert r.status_code == 403
    totals = _json.loads((await stats_payload(scoped)).body)["totals"]
    assert totals["scope_denied"] == 1 and totals["requests"] == 1
    assert totals["requests"] == (totals["ok"] + totals["rate_limited"] + totals["scope_denied"]
                                  + totals["errors"] + totals["other"])


async def test_an_unknown_status_lands_in_other_not_nowhere():
    """A status the bucket table has never seen still shows up, so a future
    outcome cannot silently disappear from the page the way scope_denied did."""
    import json as _json

    from llmgate.demo_stats import stats_payload

    app.state.meter.record("brand-new-identity", "-", "-", None, "something_new")
    app.state.demo_stats_cache = None
    totals = _json.loads((await stats_payload(app)).body)["totals"]
    assert totals["other"] >= 1
    assert totals["requests"] == (totals["ok"] + totals["rate_limited"] + totals["scope_denied"]
                                  + totals["errors"] + totals["other"])


def test_landing_page_shows_every_counter_the_stats_payload_sends():
    """The page and the payload cannot drift: each rendered counter has an id
    in the HTML and a value assignment in the page's script."""
    from llmgate.demo_html import DEMO_HTML

    for ident, field in (("c-req", "requests"), ("c-ok", "ok"), ("c-lim", "rate_limited"),
                         ("c-den", "scope_denied"), ("c-err", "errors")):
        assert f'id="{ident}"' in DEMO_HTML
        assert f"setNum('{ident}', t.{field}" in DEMO_HTML
