"""Command line interface: build the gateway from a JSON config and serve it.

Real upstream routes activate only when their required environment credential
is set (see docs/DEPLOYMENT.md); secrets never live in the config itself.
"""
import argparse
import json
import sys


def _config_error(exc: BaseException, path: str) -> str:
    """One readable line for a config the gateway cannot boot from.

    A traceback here is noise: the operator passed a file, and the useful
    information is which file and which line or variable is wrong."""
    if isinstance(exc, json.JSONDecodeError):
        return (f"{path}: invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}")
    if isinstance(exc, KeyError) and exc.args:
        return (f"{path}: required environment variable {exc.args[0]} is not set "
                f"(the config names it as keys_env or a provider credential)")
    return f"{path}: {exc}"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        prog="llmgate",
        description="An OpenAI-compatible LLM gateway: routing, failover, "
                    "streaming, per-key rate limits and usage metering.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser(
        "serve", help="Build the gateway from a JSON config and serve it.")
    serve.add_argument("--config", required=True,
                       help="Path to a JSON config (see examples.config.json).")
    serve.add_argument("--host", default="127.0.0.1",
                       help="Bind host (default 127.0.0.1).")
    serve.add_argument("--port", type=int, default=8000,
                       help="Bind port (default 8000).")
    args = parser.parse_args(argv)

    if args.command == "serve":
        import os
        if not os.path.isfile(args.config):
            parser.error(f"config not found: {args.config}")
        # Imported here so `llmgate --help` stays light.
        import uvicorn
        from .config import build_app
        try:
            app = build_app(args.config)
        except (OSError, ValueError, KeyError) as e:
            # Exit non-zero with one line, the way a CLI should fail. A
            # traceback would bury the actual problem (a malformed config or a
            # missing key variable) and read like a crash in the gateway.
            print(f"llmgate: cannot start: {_config_error(e, args.config)}", file=sys.stderr)
            raise SystemExit(2) from None
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
