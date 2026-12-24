"""CLI: argument handling and config-driven serve wiring.

uvicorn.run is patched out; these checks cover the CLI's own behavior, not a
running server (the end-to-end HTTP suites cover that)."""
import json

import pytest

from llmgate.cli import main


def _config(tmp_path):
    path = tmp_path / "sim.config.json"
    path.write_text(json.dumps({
        "keys_env": "LLMGATE_KEYS",
        "providers": [
            {"name": "sim", "type": "mock", "models": ["some-model"], "priority": 0},
        ],
    }))
    return str(path)


def test_serve_builds_app_from_config_and_runs(monkeypatch, tmp_path):
    monkeypatch.setenv("LLMGATE_KEYS", json.dumps({"k1": {"name": "t", "rate": 5, "burst": 10}}))
    calls = {}
    import uvicorn
    monkeypatch.setattr(uvicorn, "run",
                        lambda app, host=None, port=None: calls.update(app=app, host=host, port=port))
    main(["serve", "--config", _config(tmp_path), "--host", "0.0.0.0", "--port", "8123"])
    assert calls["host"] == "0.0.0.0"
    assert calls["port"] == 8123
    assert calls["app"] is not None


def test_serve_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("LLMGATE_KEYS", json.dumps({"k1": {"name": "t", "rate": 5, "burst": 10}}))
    calls = {}
    import uvicorn
    monkeypatch.setattr(uvicorn, "run",
                        lambda app, host=None, port=None: calls.update(host=host, port=port))
    main(["serve", "--config", _config(tmp_path)])
    assert calls == {"host": "127.0.0.1", "port": 8000}


def test_missing_config_rejected(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["serve", "--config", str(tmp_path / "nope.json")])
    assert exc.value.code == 2


def test_command_required():
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


# --- config errors: one readable line and a non-zero exit, never a traceback
def test_invalid_json_config_exits_two_with_the_position(monkeypatch, tmp_path, capsys):
    path = tmp_path / "broken.json"
    path.write_text('{"keys_env": "K", "providers": [')
    monkeypatch.setenv("K", "{}")
    with pytest.raises(SystemExit) as exc:
        main(["serve", "--config", str(path)])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "invalid JSON at line" in err and str(path) in err
    assert "Traceback" not in err


def test_missing_keys_env_names_the_variable(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("LLMGATE_KEYS", raising=False)
    with pytest.raises(SystemExit) as exc:
        main(["serve", "--config", _config(tmp_path)])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "LLMGATE_KEYS" in err and "not set" in err
    assert "Traceback" not in err


def test_unknown_provider_type_exits_two_with_the_reason(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("LLMGATE_KEYS", json.dumps({"k1": {"name": "t"}}))
    path = tmp_path / "bad-provider.json"
    path.write_text(json.dumps({"keys_env": "LLMGATE_KEYS",
                                "providers": [{"name": "x", "type": "telepathy", "models": ["m"]}]}))
    with pytest.raises(SystemExit) as exc:
        main(["serve", "--config", str(path)])
    assert exc.value.code == 2
    assert "telepathy" in capsys.readouterr().err


def test_unset_optional_extra_keys_env_is_not_an_error(monkeypatch, tmp_path):
    """Only a missing REQUIRED variable is a config error; the optional extra
    keys env stays optional."""
    monkeypatch.setenv("LLMGATE_KEYS", json.dumps({"k1": {"name": "t"}}))
    monkeypatch.delenv("LLMGATE_KEYS_EXTRA", raising=False)
    calls = {}
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, host=None, port=None: calls.update(ok=True))
    main(["serve", "--config", _config(tmp_path)])
    assert calls.get("ok") is True
