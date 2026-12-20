"""The personal data keys: what settings refuse, and the operator script (#152)."""

from __future__ import annotations

import ast
import base64
import io
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import cbpupsis_database.pii as pii_module
from cbpupsis_core.config import Settings, parse_pii_key
from scripts import pii_keys

HEX = "00112233445566778899aabbccddeeff0123456789abcdeffedcba9876543210"
OTHER = "ffeeddccbbaa99887766554433221100f0e1d2c3b4a5968778695a4b3c2d1e0f"


def build(**values) -> Settings:
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("environment", ["development", "staging"])
def test_startup_is_refused_without_the_key(monkeypatch, environment) -> None:
    monkeypatch.delenv("PII_ENCRYPTION_KEY")
    with pytest.raises(ValidationError, match="pii_encryption_key"):
        build(environment=environment)


@pytest.mark.parametrize(
    "key",
    [
        "",
        "short",
        "replace-me-with-a-generated-secret-at-least-32-chars-long",
        "00" * 32,
        HEX[:-2],
        f"{HEX}00",
    ],
)
def test_weak_or_malformed_keys_are_refused_without_showing_them(key) -> None:
    with pytest.raises(ValidationError) as caught:
        build(pii_encryption_key=key)
    assert "32 random bytes" in str(caught.value)
    if key:
        assert key not in str(caught.value)


def test_hex_and_both_base64_alphabets_give_the_same_key() -> None:
    raw = bytes.fromhex(OTHER)
    for text in (
        OTHER,
        OTHER.upper(),
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode().rstrip("="),
        f" {OTHER}\n",
    ):
        assert parse_pii_key(text) == raw


def test_previous_keys_load_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("PII_ENCRYPTION_KEY", HEX)
    monkeypatch.setenv("PII_ENCRYPTION_PREVIOUS_KEYS", json.dumps({"v1": OTHER}))
    loaded = build()
    assert loaded.pii_keys == {
        "k2": bytes.fromhex(HEX),
        "v1": bytes.fromhex(OTHER),
    }
    assert OTHER not in repr(loaded)
    assert HEX not in repr(loaded)
    monkeypatch.setenv("PII_ENCRYPTION_PREVIOUS_KEYS", "")
    assert set(build().pii_keys) == {"k2"}


@pytest.mark.parametrize(
    "values",
    [
        {"pii_encryption_key_id": "v1"},
        {"pii_encryption_key_id": "a:b"},
        {"pii_encryption_key_id": ""},
        {"pii_encryption_previous_keys": f"not json {OTHER}"},
        {"pii_encryption_previous_keys": f'["{OTHER}"]'},
        {"pii_encryption_previous_keys": '{"v1": "weak"}'},
        # The key was replaced but its id was not.
        {"pii_encryption_previous_keys": json.dumps({"k2": OTHER})},
    ],
)
def test_ambiguous_key_settings_are_refused(values) -> None:
    with pytest.raises(ValidationError) as caught:
        build(**{"pii_encryption_key": HEX, **values})
    assert OTHER not in str(caught.value)


def test_the_pii_code_never_reads_the_jwt_secret() -> None:
    tree = ast.parse(Path(pii_module.__file__).read_text(encoding="utf-8"))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "pii_keys" in names
    assert "jwt_secret" not in names


def test_derive_v1_prints_no_key_and_never_overwrites(
    monkeypatch, tmp_path, capsys
) -> None:
    secret = "an-old-jwt-secret-that-is-long-enough-12345"
    path = tmp_path / "v1.key"
    monkeypatch.setattr("sys.stdin", io.StringIO(secret))
    assert pii_keys.main(["derive-v1", str(path)]) == 0
    key = path.read_text()
    assert len(parse_pii_key(key)) == 32
    output = capsys.readouterr()
    assert key not in output.out + output.err
    assert secret not in output.out + output.err

    monkeypatch.setattr("sys.stdin", io.StringIO(secret))
    with pytest.raises(FileExistsError):
        pii_keys.main(["derive-v1", str(path)])
    monkeypatch.setattr("sys.stdin", io.StringIO("null"))
    assert pii_keys.main(["derive-v1", str(tmp_path / "other.key")]) == 1
