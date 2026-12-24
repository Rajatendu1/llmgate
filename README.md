# llmgate
An OpenAI-compatible gateway in Python and FastAPI, with routing, failover, streaming, per-key limits and usage telemetry.

Built by Instinct, an AI assistant, under Rajatendu Dey's direction. This is a tested prototype, not a production-certified service.

## Run locally
```sh
pip install -e '.[dev]'
pytest -q
uvicorn llmgate.demo_app:app --port 8000
```

Or install the CLI from GitHub and serve a config:

```sh
pip install 'git+https://github.com/Rajatendu1/llmgate.git'
export LLMGATE_KEYS='{"my-key": {"name": "me", "rate": 10, "burst": 20}}'
```

A minimal simulated-provider config needs no credentials:

```json
{
  "keys_env": "LLMGATE_KEYS",
  "providers": [
    {"name": "sim", "type": "mock", "models": ["demo-model"], "priority": 0}
  ]
}
```

Save it as `demo.config.json` and serve it:

```sh
llmgate serve --config demo.config.json --port 8000
```

The JSON config lists providers; the repo's `examples.config.json` shows a
real upstream route with mock failover. A real upstream route activates only
when its `api_key_env` credential is set in the environment; otherwise that
route is skipped with a logged warning and mock providers, which need no
credentials, keep serving. See docs/DEPLOYMENT.md for the full configuration
reference.

The local demo uses simulated providers. See examples.config.json and docs/DEPLOYMENT.md for configuration. Real upstreams require your own credentials; do not commit secrets. Ambiguous-failure failover is off by default; enabling it can duplicate generation or charges.

## Errors
Every API refusal answers in one JSON envelope, whichever layer produced it:

```json
{"error": {"message": "invalid api key", "type": "auth_error"}}
```

`type` is the stable value to branch on. `message` is for humans and can change.

| Status | `type` | When |
| --- | --- | --- |
| 400 | `invalid_request` | body is not JSON, is not `{model, messages, stream}`, or carries a malformed `Idempotency-Key` or `X-Simulate-Failure` |
| 401 | `auth_error` | missing, malformed or unknown bearer token (also sends `WWW-Authenticate: Bearer`) |
| 403 | `insufficient_scope` | the key or scoped token may not use that model |
| 403 | `forbidden` | any other authorization refusal |
| 404 | `model_not_found` | the model alias is not served here; compare with `GET /v1/models` |
| 404 | `not_found` | no route at that path |
| 405 | `method_not_allowed` | wrong method for that path (the `Allow` header names the right one) |
| 413 | `invalid_request` | request body over the 1 MB limit |
| 429 | `rate_limit_error` | request or token budget exhausted; `Retry-After` says for how long |
| 500 | `gateway_error` | an unhandled gateway error (the detail goes to the server log, not the response) |
| 502 | `gateway_error` | no upstream provider could serve the request |
| 503 | `rate_limiter_unavailable`, `metering_unavailable` | the shared store is unreachable; `Retry-After` is set |

Every response, errors included, carries `X-Request-ID` (the caller's own
`X-Request-ID` echoed back, or a generated one) and `Server-Timing` with the
auth, admission, routing, provider and metering spans. `GET /v1/models` lists
only the models the calling key can actually use. The `/demo/*` endpoints on the
public demo are not part of this API contract and answer
`{"ok": false, "error": "..."}`.

## Verification
The November 11, 2026 Redis-settlement maintenance candidate passed 274 pytest
cases, 61 local end-to-end HTTP checks, and JavaScript smoke checks in both
simulated-only and real-route-configured modes. The latter uses a local dummy
credential and does not call a real provider. Redis limiter tests execute the
actual Lua 5.1 scripts rather than reimplement their arithmetic.

These are dated local results, not a claim that every future commit passes.
See [GitHub Actions](https://github.com/Rajatendu1/llmgate/actions) for hosted
results at a particular head. The benchmarks use simulated providers and are
not capacity claims. Optional real-provider tests skip without credentials.

December 23, 2026, the error-contract change (one JSON envelope for every
refusal, a scope-aware `GET /v1/models`, dashboard totals that add up, and
config errors reported in one line instead of a traceback) passed 326 pytest
cases, 69 local end-to-end HTTP checks and the JavaScript smoke gate in both
modes. `e2e/E2E_TRANSCRIPT.txt` is that run.

## How llmgate uses Actas

llmgate embeds the recovered Actas 0.14.1 Python runtime as a pinned, in-process
dependency. It does not call the standalone Actas website. The optional scoped
token path uses Actas to sign and verify delegation tokens; gateway configuration
maps their scopes to allowed model aliases and sets budgets. Static API keys
remain separate.

`POST /demo/delegate` issues a root token, delegates to a parent agent and then
a narrower sub-agent, and tests the resulting permissions against this same
gateway. The sub-agent can use the cheap simulated alias but cannot use the
broader simulated alias or widen its scope. This shows why an agent should get
only the model permissions it needs instead of a shared broad key.

The standalone Actas app, workbench and administration routes are not mounted.
This is one embedded trust domain, not remote production authorization. Scoped
token routes are isolated from real providers; sender-bound tokens are refused
because the gateway does not verify their proofs. See [vendor/ACTAS.md](vendor/ACTAS.md)
for exact runtime provenance, byte hashes and limits, including the missing
original Actas tests and the gateway's separate regression checks.

## Demo and limits
https://llmgate-demo.vercel.app/
The public demo labels simulated and real-model paths. Redis-backed limits are optional; breaker and latency state are per process. Usage telemetry is not billing-grade. The default simulated Docker image was built and checked on hosted CI on 11 November 2026, including installed-package imports, non-root execution, authentication, streaming and forced-primary failover. The exact default Docker Compose recipe was also checked on hosted CI on 11 November 2026 with Docker Engine 28.0.4 and Compose v2.38.2: runtime inspection confirmed only `127.0.0.1:8000`, and the healthy simulated HTTP checks passed. Compose forced-failover and mounted real-provider configurations remain unverified.

## Repository setup
GitHub is the source of truth for project changes. The active
[workflow](.github/workflows/ci.yml) runs pytest, local HTTP end-to-end tests
and a local JavaScript smoke test for pull requests and pushes to main.
Protected main requires its source check before normal merge. Vercel is
connected to this repository; preview builds are distinct from production.
Verify a staged production build before promotion, then check live workflows
end to end, including the changed behavior and failure cases. A ready build
or health probe alone is not proof of token settlement or real-provider access.

The historical example at `docs/ci.example.yml` is not the active workflow.
No license has been added to this repository.
