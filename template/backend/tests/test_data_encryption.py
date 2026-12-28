"""Secrets stored in the database: separate keys and rotation (Keelstone)."""

from types import SimpleNamespace

import pytest
from cryptography.fernet import InvalidToken

from app.core import crypto
from app.core.config import settings

OLD = "a" * 64
NEW = "b" * 64


def test_secrets_are_encrypted_and_never_stored_as_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", [NEW])
    stored = crypto.encrypt_secret("client-secret-value")
    assert stored.startswith("enc:") and "client-secret-value" not in stored
    assert crypto.decrypt_secret(stored) == "client-secret-value"


def test_a_new_key_in_front_still_reads_old_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", [OLD])
    stored = crypto.encrypt_secret("token")
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", [NEW, OLD])
    assert crypto.decrypt_secret(stored) == "token"
    rotated = crypto.rotate_secret(stored)
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", [NEW])
    assert crypto.decrypt_secret(rotated) == "token"
    with pytest.raises(InvalidToken):
        crypto.decrypt_secret(stored)


def test_values_written_before_the_data_keys_still_decrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = crypto.encrypt_value("token", settings.SECRET_KEY)
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", [NEW])
    assert crypto.decrypt_secret(legacy) == "token"


def test_the_setting_accepts_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATA_ENCRYPTION_KEYS", f"{NEW}, {OLD}")
    assert type(settings)().DATA_ENCRYPTION_KEYS == [NEW, OLD]


def test_a_value_that_is_not_encrypted_is_encrypted_by_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEYS", [NEW])
    rotated = crypto.rotate_secret("plain-value")
    assert crypto.is_encrypted(rotated) and "plain-value" not in rotated
    assert crypto.decrypt_secret(rotated) == "plain-value"


def test_values_of_the_legacy_channel_key_still_decrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Renders with channels encrypted with ``CHANNEL_ENCRYPTION_KEY`` before the data keys."""
    from app.core import config

    legacy_key = "c" * 64
    stored = crypto.encrypt_value("bot-token", legacy_key)
    stub = SimpleNamespace(
        DATA_ENCRYPTION_KEYS=[NEW],
        CHANNEL_ENCRYPTION_KEY=legacy_key,
        SECRET_KEY=OLD,
        APP_PROCESS="api",
        ENVIRONMENT="local",
    )
    monkeypatch.setattr(config, "settings", stub)
    assert crypto.decrypt_secret(stored) == "bot-token"


def test_only_prefixed_strings_count_as_encrypted() -> None:
    stored = crypto.encrypt_value("value", OLD)
    assert crypto.is_encrypted(stored)
    assert not crypto.is_encrypted("value")
    assert not crypto.is_encrypted(None)
    assert not crypto.is_encrypted(b"enc:bytes")


def test_the_single_key_helpers_round_trip_and_pass_plain_text_through() -> None:
    stored = crypto.encrypt_value("value", OLD)
    assert crypto.decrypt_value(stored, OLD) == "value"
    assert crypto.decrypt_value("value", OLD) == "value"
    with pytest.raises(InvalidToken):
        crypto.decrypt_value(stored, NEW)


DEVELOPMENT_SECRET_KEY = type(settings).model_fields["SECRET_KEY"].default
CHANNEL = "c" * 64


def _process(monkeypatch: pytest.MonkeyPatch, process: str, environment: str = "production") -> None:
    """The settings of a process, the channel key included where the project has none."""
    values = {name: getattr(settings, name) for name in type(settings).model_fields}
    values.update(
        APP_PROCESS=process,
        ENVIRONMENT=environment,
        DATA_ENCRYPTION_KEYS=[NEW],
        CHANNEL_ENCRYPTION_KEY=CHANNEL,
        # The worker does not receive SECRET_KEY: its settings hold the development default.
        SECRET_KEY=DEVELOPMENT_SECRET_KEY if process == "turn_worker" else OLD,
    )
    monkeypatch.setattr("app.core.config.settings", SimpleNamespace(**values))


def test_a_deployed_turn_worker_opens_the_data_and_channel_keys_only(monkeypatch: pytest.MonkeyPatch) -> None:
    under_data = crypto.encrypt_value("data", NEW)
    under_channel = crypto.encrypt_value("channel", CHANNEL)
    under_default = crypto.encrypt_value("default", DEVELOPMENT_SECRET_KEY)
    _process(monkeypatch, "turn_worker")
    assert crypto.decrypt_secret(under_data) == "data"
    assert crypto.decrypt_secret(under_channel) == "channel"
    # A publicly known key is not in its list: the value is refused, with the reason.
    with pytest.raises(crypto.UndecryptableSecret, match="SECRET_KEY"):
        crypto.decrypt_secret(under_default)
    # It writes with the newest data key, never with the default.
    assert crypto.decrypt_value(crypto.encrypt_secret("x"), NEW) == "x"


def test_the_api_keeps_its_signing_key_for_older_values(monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = crypto.encrypt_value("token", OLD)
    _process(monkeypatch, "api")
    assert crypto.decrypt_secret(legacy) == "token"
    with pytest.raises(InvalidToken) as refused:
        crypto.decrypt_secret(crypto.encrypt_value("token", "d" * 64))
    assert type(refused.value) is InvalidToken


def test_a_turn_worker_in_development_keeps_the_keys_of_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    """In development it reads backend/.env whole, SECRET_KEY included."""
    legacy = crypto.encrypt_value("token", DEVELOPMENT_SECRET_KEY)
    _process(monkeypatch, "turn_worker", environment="local")
    assert crypto.decrypt_secret(legacy) == "token"
