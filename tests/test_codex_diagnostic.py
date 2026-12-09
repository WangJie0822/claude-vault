"""使用真实 CLI 的嵌套错误形态，防止日志原文泄漏。"""
import json
import pytest
from context_vault import codex_model as model


def test_desktop_version_is_bounded():
    assert model._VERSION.fullmatch("0.163.0-alpha.10.2")
    assert not model._VERSION.fullmatch("0.163.0-alpha.10.2.secret")


def test_missing_cli_has_diagnostics(monkeypatch):
    monkeypatch.setattr(model, "find_codex", lambda: None)
    diag = {}
    assert model.call_codex("query", selection={"model": "gpt-6.2-sol"}, diagnostics=diag) is None
    assert diag["cli_version"] == "unknown"
    assert diag["requested_model"] == "gpt-6.2-sol"
    assert model.LAST_FAIL == "no_codex"


def test_terminal_network_and_no_model_guess():
    event = {"type": "turn.failed", "error": {"message": "error sending request for url (secret)"}}
    assert model.execution_status(json.dumps(event), {}) == "network"
    event["error"]["message"] = "error sending request\u2028detail"
    assert model.execution_status(json.dumps(event, ensure_ascii=False), {}) == "network"
    assert model.execution_status(json.dumps({"type": "error", "message": "connection failed"}), {}) == "exit_nonzero"
    assert model.safe_model("https://private.invalid/key") == "unknown"
    diag = {}
    model.execution_status(json.dumps({"type": "turn.completed", "model": "gpt-6.2-sol"}), diag)
    assert diag == {"reported_model": "gpt-6.2-sol"}


@pytest.mark.parametrize("status,code,expected", [
    (400, "model_not_found", "model_unavailable"), (401, "invalid_api_key", "auth"),
    (429, "", "rate_limit"), (503, "", "server"), (400, "", "exit_nonzero"),
])
def test_diagnostic(monkeypatch, status, code, expected):
    monkeypatch.setattr(model, "find_codex", lambda: "/fake/codex")
    def run(argv, **kwargs):
        if "--version" in argv:
            return 0, "codex-cli 0.171.0-alpha.13"
        if "mcp" in argv:
            return 0, "[]"
        error = {"status": status, "error": {"code": code, "message": "sensitive"}}
        return 1, json.dumps({"type": "turn.failed", "error": {"message": json.dumps(error)}})
    diag = {}
    assert model.call_codex("secret", selection={"model":"gpt-6.2-sol"}, runner=run, diagnostics=diag) is None
    assert model.LAST_FAIL == expected
    assert diag["cli_version"] == "0.171.0-alpha.13"
    assert diag["requested_model"] == "gpt-6.2-sol"
    assert "sensitive" not in str(diag)
