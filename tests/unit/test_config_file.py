"""Pins langfuse.json loading: inline values, key files, and its place between
plain env vars and wizard values in the precedence order."""

import json
from pathlib import Path
from typing import Any

import pytest


CORE_NAMES = [
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_USER_ID",
]


@pytest.fixture(autouse=True)
def clean_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in CORE_NAMES:
        for key in (
            name,
            f"CC_{name}",
            f"CLAUDE_PLUGIN_OPTION_{name}",
            f"CLAUDE_PLUGIN_OPTION_CC_{name}",
        ):
            monkeypatch.delenv(key, raising=False)


def _write(path: Path, data: Any) -> Path:
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


# ----------------- load_config_file -----------------

def test_missing_file_yields_nothing(hook_module: Any, tmp_path: Path):
    assert hook_module.load_config_file(tmp_path / "langfuse.json") == ({}, [])


def test_maps_inline_fields_to_option_names(hook_module: Any, tmp_path: Path):
    path = _write(tmp_path / "langfuse.json", {
        "publicKey": "pk-lf-inline",
        "secretKey": "sk-lf-inline",
        "baseUrl": "https://langfuse.example.com",
        "userId": "u1",
        "traceName": "{repo} · claude-code",
        "captureImages": False,
    })

    values, warnings = hook_module.load_config_file(path)

    assert warnings == []
    assert values == {
        "LANGFUSE_PUBLIC_KEY": "pk-lf-inline",
        "LANGFUSE_SECRET_KEY": "sk-lf-inline",
        "LANGFUSE_BASE_URL": "https://langfuse.example.com",
        "LANGFUSE_USER_ID": "u1",
        "CC_LANGFUSE_TRACE_NAME": "{repo} · claude-code",
        "CC_LANGFUSE_CAPTURE_IMAGES": "false",
    }


def test_reads_keys_from_key_files_and_trims_newline(hook_module: Any, tmp_path: Path):
    pk = _write(tmp_path / "pk", "pk-lf-from-file\n")
    sk = _write(tmp_path / "sk", "sk-lf-from-file\n")
    path = _write(tmp_path / "langfuse.json", {"publicKeyFile": str(pk), "secretKeyFile": str(sk)})

    values, warnings = hook_module.load_config_file(path)

    assert warnings == []
    assert values["LANGFUSE_PUBLIC_KEY"] == "pk-lf-from-file"
    assert values["LANGFUSE_SECRET_KEY"] == "sk-lf-from-file"


def test_resolves_relative_key_files_against_the_config_dir(hook_module: Any, tmp_path: Path):
    (tmp_path / "secrets").mkdir()
    _write(tmp_path / "secrets" / "sk", "sk-lf-rel")
    path = _write(tmp_path / "langfuse.json", {"secretKeyFile": "secrets/sk"})

    values, _ = hook_module.load_config_file(path)

    assert values["LANGFUSE_SECRET_KEY"] == "sk-lf-rel"


def test_expands_home_in_key_file_paths(hook_module: Any, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _write(tmp_path / "sk", "sk-lf-home")
    path = _write(tmp_path / "langfuse.json", {"secretKeyFile": "~/sk"})

    values, _ = hook_module.load_config_file(path)

    assert values["LANGFUSE_SECRET_KEY"] == "sk-lf-home"


def test_inline_key_wins_over_key_file(hook_module: Any, tmp_path: Path):
    sk = _write(tmp_path / "sk", "sk-lf-from-file")
    path = _write(tmp_path / "langfuse.json", {"secretKey": "sk-lf-inline", "secretKeyFile": str(sk)})

    values, _ = hook_module.load_config_file(path)

    assert values["LANGFUSE_SECRET_KEY"] == "sk-lf-inline"


def test_unreadable_or_empty_key_file_warns_without_leaking(hook_module: Any, tmp_path: Path):
    pk = _write(tmp_path / "pk", "\n")
    path = _write(tmp_path / "langfuse.json", {
        "publicKeyFile": str(pk),
        "secretKeyFile": str(tmp_path / "missing"),
    })

    values, warnings = hook_module.load_config_file(path)

    assert values == {}
    assert len(warnings) == 2
    assert warnings[0].startswith("publicKeyFile unreadable")
    assert warnings[1].startswith("secretKeyFile unreadable")


def test_malformed_file_is_ignored_with_a_warning(hook_module: Any, tmp_path: Path):
    path = _write(tmp_path / "langfuse.json", "{not json")

    values, warnings = hook_module.load_config_file(path)

    assert values == {}
    assert len(warnings) == 1 and "Ignoring unreadable" in warnings[0]


def test_config_file_path_follows_claude_config_dir(hook_module: Any, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))

    assert hook_module.config_file_path() == tmp_path / "langfuse.json"


# ----------------- precedence -----------------

def test_file_value_sits_between_env_and_wizard(hook_module: Any, monkeypatch):
    monkeypatch.setattr(hook_module, "_FILE_OPTIONS", {"LANGFUSE_PUBLIC_KEY": "pk-lf-file"})
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_LANGFUSE_PUBLIC_KEY", "pk-lf-wizard")

    assert hook_module._opt("LANGFUSE_PUBLIC_KEY") == "pk-lf-file"
    assert hook_module._core_opt("LANGFUSE_PUBLIC_KEY") == ("pk-lf-file", "file")

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-env")

    assert hook_module._opt("LANGFUSE_PUBLIC_KEY") == "pk-lf-env"
    assert hook_module._core_opt("LANGFUSE_PUBLIC_KEY") == ("pk-lf-env", "env")


def test_config_built_entirely_from_the_file(hook_module: Any, monkeypatch):
    monkeypatch.setattr(hook_module, "_FILE_OPTIONS", {
        "LANGFUSE_PUBLIC_KEY": "pk-lf-file",
        "LANGFUSE_SECRET_KEY": "sk-lf-file",
        "LANGFUSE_BASE_URL": "https://langfuse.example.com",
        "LANGFUSE_USER_ID": "u1",
    })

    config = hook_module.get_langfuse_config()

    assert config is not None
    assert (config.public_key, config.secret_key) == ("pk-lf-file", "sk-lf-file")
    assert config.host == "https://langfuse.example.com"
    assert config.user_id == "u1"
