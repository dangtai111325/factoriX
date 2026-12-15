"""Runtime secret-file loading, DSN assembly, Settings integration and no-log guarantees."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from factorix_core import secret_files as SF
from factorix.platform import settings as S

SECRET = "s3cr3t-value-never-log-9f2a-0123456789abcdef"
OTHER = "other-secret-value-never-log-7c1b-0123456789"


def _secret_file(tmp_path: Path, name: str, content: str | bytes = SECRET + "\n") -> Path:
    path = tmp_path / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def test_direct_environment_remains_backward_compatible() -> None:
    env = {"FACTORIX_DATA_KEY": SECRET}
    assert SF.resolve_secret("FACTORIX_DATA_KEY", env) == SECRET
    assert SF.resolve_secret("FACTORIX_DATABASE_URL", env) is None


def test_file_secret_is_loaded_and_whitespace_trimmed(tmp_path: Path) -> None:
    path = _secret_file(tmp_path, "data_key", f"  {SECRET} \r\n")
    env = {"FACTORIX_DATA_KEY_FILE": str(path)}
    assert SF.resolve_secret("FACTORIX_DATA_KEY", env) == SECRET


def test_file_and_env_conflict_fails_closed_without_leaking_values(tmp_path: Path) -> None:
    path = _secret_file(tmp_path, "db_pw", OTHER + "\n")
    env = {"FACTORIX_DATABASE_PASSWORD": SECRET, "FACTORIX_DATABASE_PASSWORD_FILE": str(path)}
    with pytest.raises(SF.SecretConflictError) as exc:
        SF.resolve_secret("FACTORIX_DATABASE_PASSWORD", env)
    message = str(exc.value)
    assert "FACTORIX_DATABASE_PASSWORD" in message and "FACTORIX_DATABASE_PASSWORD_FILE" in message
    assert SECRET not in message and OTHER not in message


def test_matching_env_and_file_value_is_accepted(tmp_path: Path) -> None:
    path = _secret_file(tmp_path, "token", SECRET + "\n")
    env = {"FACTORIX_BOOTSTRAP_TOKEN": SECRET, "FACTORIX_BOOTSTRAP_TOKEN_FILE": str(path)}
    assert SF.resolve_secret("FACTORIX_BOOTSTRAP_TOKEN", env) == SECRET


def test_empty_whitespace_and_control_secrets_fail_closed(tmp_path: Path) -> None:
    empty = _secret_file(tmp_path, "empty", " \r\n\t")
    with pytest.raises(SF.SecretFileError) as exc:
        SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(empty)})
    assert SECRET not in str(exc.value)
    control = _secret_file(tmp_path, "control", "line1\nline2\n")
    with pytest.raises(SF.SecretFileError):
        SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(control)})
    nul = _secret_file(tmp_path, "nul", b"abc\x00def")
    with pytest.raises(SF.SecretFileError):
        SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(nul)})


def test_non_regular_oversized_and_invalid_utf8_files_fail_closed(tmp_path: Path) -> None:
    import os

    oversized = tmp_path / "oversized"
    oversized.write_bytes(b"a" * (SF.MAX_SECRET_FILE_BYTES + 1))
    with pytest.raises(SF.SecretFileError, match="maximum"):
        SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(oversized)})
    invalid = tmp_path / "invalid_utf8"
    invalid.write_bytes(b"\xff\xfe" + SECRET.encode("utf-8"))
    with pytest.raises(SF.SecretFileError, match="UTF-8") as exc:
        SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(invalid)})
    assert SECRET not in str(exc.value)
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "fifo"
        os.mkfifo(fifo)
        with pytest.raises(SF.SecretFileError, match="regular file"):
            SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(fifo)})


def test_missing_or_unreadable_secret_file_fails_closed(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    with pytest.raises(SF.SecretFileError) as exc:
        SF.resolve_secret("FACTORIX_DATA_KEY", {"FACTORIX_DATA_KEY_FILE": str(missing)})
    assert "FACTORIX_DATA_KEY_FILE" in str(exc.value)
    assert SECRET not in str(exc.value)


def test_dsn_assembly_uses_file_password_and_percent_encodes(tmp_path: Path) -> None:
    password = "p@ss:w/rd? #1"
    path = _secret_file(tmp_path, "db_pw", password + "\n")
    env = {
        "FACTORIX_DATABASE_USER": "factorix_app",
        "FACTORIX_DATABASE_PASSWORD_FILE": str(path),
        "FACTORIX_DATABASE_HOST": "postgres",
        "FACTORIX_DATABASE_PORT": "5432",
        "FACTORIX_DATABASE_NAME": "factorix",
    }
    url = SF.resolve_database_url(env)
    assert url is not None and url.startswith("postgresql+asyncpg://factorix_app:")
    assert "p%40ss%3Aw%2Frd%3F%20%231" in url
    assert password not in url
    assert SF.database_target(url) == "postgres:5432/factorix"
    assert password not in SF.database_target(url)
    assert SF.database_host(url) == "postgres"


def test_dsn_url_file_takes_precedence_and_conflict_fails(tmp_path: Path) -> None:
    file_url = "postgresql+asyncpg://app:pw@postgres:5432/factorix"
    path = _secret_file(tmp_path, "url", file_url + "\n")
    assert SF.resolve_database_url({"FACTORIX_DATABASE_URL_FILE": str(path)}) == file_url
    with pytest.raises(SF.SecretConflictError):
        SF.resolve_database_url(
            {
                "FACTORIX_DATABASE_URL": "postgresql+asyncpg://other:pw@postgres:5432/factorix",
                "FACTORIX_DATABASE_URL_FILE": str(path),
            }
        )


def test_validate_secret_inputs_fails_on_any_malformed_file() -> None:
    with pytest.raises(SF.SecretFileError):
        SF.validate_secret_inputs({"FACTORIX_TDENGINE_DSN_FILE": "/definitely/missing/secret"})


def test_settings_reads_file_secrets_and_dsn_assembly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_file = _secret_file(tmp_path, "database", "postgresql+asyncpg://app:pw@postgres:5432/factorix\n")
    key_file = _secret_file(tmp_path, "data_key", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=\n")
    rmq_file = _secret_file(tmp_path, "rmq", "amqp://u:p@broker:5672/\n")
    monkeypatch.delenv("FACTORIX_DATABASE_URL", raising=False)
    monkeypatch.delenv("FACTORIX_DATA_KEY", raising=False)
    monkeypatch.delenv("FACTORIX_RABBITMQ_URL", raising=False)
    monkeypatch.setenv("FACTORIX_DATABASE_URL_FILE", str(db_file))
    monkeypatch.setenv("FACTORIX_DATA_KEY_FILE", str(key_file))
    monkeypatch.setenv("FACTORIX_RABBITMQ_URL_FILE", str(rmq_file))
    monkeypatch.setenv("FACTORIX_RABBITMQ_MGMT_URL", "http://broker:15672")
    cfg = S.Settings()
    assert cfg.database_url == "postgresql+asyncpg://app:pw@postgres:5432/factorix"
    assert cfg.data_key.startswith("MDEy")
    assert cfg.rabbitmq_url == "amqp://u:p@broker:5672/"
    assert cfg.security_profile == "legacy"


def test_explicit_settings_argument_takes_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _secret_file(tmp_path, "data_key", OTHER + "\n")
    monkeypatch.setenv("FACTORIX_DATA_KEY_FILE", str(path))
    explicit = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
    cfg = S.Settings(data_key=explicit)
    assert cfg.data_key == explicit


def test_settings_conflicting_file_and_env_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _secret_file(tmp_path, "data_key", OTHER + "\n")
    monkeypatch.setenv("FACTORIX_DATA_KEY", SECRET)
    monkeypatch.setenv("FACTORIX_DATA_KEY_FILE", str(path))
    with pytest.raises(SF.SecretConflictError) as exc:
        S.Settings()
    assert SECRET not in str(exc.value) and OTHER not in str(exc.value)


def test_settings_does_not_log_secret_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = _secret_file(tmp_path, "data_key", SECRET + "\n")
    monkeypatch.delenv("FACTORIX_DATA_KEY", raising=False)
    monkeypatch.setenv("FACTORIX_DATA_KEY_FILE", str(path))
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    with caplog.at_level(logging.DEBUG):
        cfg = S.Settings()
        assert cfg.data_key == SECRET
        assert cfg.security_profile == "managed"
    assert SECRET not in caplog.text


def test_settings_validation_error_does_not_echo_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _secret_file(tmp_path, "short_key", "short-secret-never-echo\n")
    monkeypatch.delenv("FACTORIX_DATA_KEY", raising=False)
    monkeypatch.setenv("FACTORIX_DATA_KEY_FILE", str(path))
    with pytest.raises(Exception) as exc:
        S.Settings()
    assert "short-secret-never-echo" not in str(exc.value)


def test_acquisition_resolves_file_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from factorix_acquisition import __main__ as acq_main

    db_file = _secret_file(tmp_path, "db", "postgresql+asyncpg://app:pw@postgres:5432/factorix\n")
    key_file = _secret_file(tmp_path, "key", SECRET + "\n")
    rmq_file = _secret_file(tmp_path, "rmq", "amqp://u:p@broker:5672/\n")
    for name in ("FACTORIX_DATABASE_URL", "FACTORIX_DATA_KEY", "FACTORIX_RABBITMQ_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FACTORIX_DATABASE_URL_FILE", str(db_file))
    monkeypatch.setenv("FACTORIX_DATA_KEY_FILE", str(key_file))
    monkeypatch.setenv("FACTORIX_RABBITMQ_URL_FILE", str(rmq_file))
    dsn, key, amqp = acq_main.resolve_runtime_secrets()
    assert dsn.startswith("postgresql+asyncpg://app:") and key == SECRET and amqp.startswith("amqp://")