"""A production start refuses development defaults for secrets (Keelstone).

Evidence for configuration management: every secret with a development default must be set
before the application runs with ENVIRONMENT=production.
"""

import base64
import math
import random
import re
import secrets
import string
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import (
    DEPLOYED_KEY_IDS,
    MAX_DEPLOYED_ACCESS_TOKEN_MINUTES,
    MIN_DEPLOYED_KEY_ID_LENGTH,
    MIN_DEPLOYED_SECRET_DISTINCT_CHARACTERS,
    MIN_DEPLOYED_SECRET_LENGTH,
    MIN_GENERATED_KEY_ID_DISTINCT_CHARACTERS,
    MIN_PROJECT_SECRET_WORD_LENGTH,
    MIN_SIGNING_KEY_LENGTH,
    OPTIONAL_SECRETS_WHEN_DEPLOYED,
    PROJECT_SECRET_WORD,
    PUBLISHED_DEVELOPMENT_SECRETS,
    SECRETS_NOT_CHECKED_WHEN_DEPLOYED,
    SECRETS_WHEN_DEPLOYED,
    WEAK_SECRET_RULE,
    Settings,
    is_generated_key_id,
    is_placeholder_secret,
    is_weak_key_id,
    is_weak_secret,
)
from app.core.secret_rules import _MIN_DOUBLED_SHARE

DEFAULTED_SECRETS = tuple(
    name
    for name in (
        "SECRET_KEY",
        "POSTGRES_PASSWORD",
        "POSTGRES_APP_PASSWORD",
        "DATA_ENCRYPTION_KEYS",
        "PROMETHEUS_AUTH_TOKEN",
        "LOG_REFERENCE_KEY",
    )
    if name in Settings.model_fields
)
ENV_EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"
# Published with the project, outside the backend image: the settings keep a copy of its values.
GARAGE_DEVELOPMENT_ENV = Path(__file__).resolve().parents[2] / "garage" / "development.env"
DEPLOYED_SECRETS = tuple(name for name in SECRETS_WHEN_DEPLOYED if name in Settings.model_fields)
OPTIONAL_SECRETS = tuple(
    name for name in OPTIONAL_SECRETS_WHEN_DEPLOYED if name in Settings.model_fields
)


def _example_secrets() -> dict[str, str]:
    """The secrets as .env.example writes them: copied unchanged, they must not start."""
    values = {}
    checked = (*SECRETS_WHEN_DEPLOYED, *OPTIONAL_SECRETS_WHEN_DEPLOYED)
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name in checked and name in Settings.model_fields and value:
            values[name] = value.split("#")[0].strip()
    return values


# Secrets validated for their length in every environment, before the deployed-secret rule.
KEYS_WITH_A_LENGTH_CHECK = ("SECRET_KEY", "AUDIT_PSEUDONYM_KEY", "LOG_REFERENCE_KEY")


def _refused_by_the_rule(name: str) -> str:
    """The refusal of the deployed-secret rule for this setting alone, as a pattern."""
    return rf"(?<![A-Z0-9_]){name} {re.escape(WEAK_SECRET_RULE)}"


def _assert_refused_by_the_rule(name: str, value: str) -> None:
    """The rule refuses the value, and the start fails with the rule's own message.

    SECRET_KEY and AUDIT_PSEUDONYM_KEY have a stricter length check of their own
    (MIN_SIGNING_KEY_LENGTH), which runs first and stops the validation: for a shorter value
    that message is the one shown, and ``is_weak_secret`` proves the rule.
    """
    assert is_weak_secret(value), value
    if name in KEYS_WITH_A_LENGTH_CHECK and len(value.strip()) < MIN_SIGNING_KEY_LENGTH:
        match = f"{name} must be at least {MIN_SIGNING_KEY_LENGTH} characters"
    else:
        match = _refused_by_the_rule(name)
    with pytest.raises(ValidationError, match=match):
        _production(**{name: value})


def _production(environment: str = "production", **overrides: object) -> Settings:
    values: dict[str, object] = {
        "ENVIRONMENT": environment,
        "SECRET_KEY": secrets.token_hex(32),
        "AUDIT_PSEUDONYM_KEY": secrets.token_hex(32),
        "LOG_REFERENCE_KEY": secrets.token_hex(32),
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "POSTGRES_APP_PASSWORD": secrets.token_hex(24),
        "DATA_ENCRYPTION_KEYS": [secrets.token_hex(32)],
        "CORS_ORIGINS": ["https://app.example.com"],
        **overrides,
    }
    if "PROMETHEUS_AUTH_TOKEN" in Settings.model_fields:
        values.setdefault("PROMETHEUS_AUTH_TOKEN", secrets.token_hex(32))
    if "QDRANT_API_KEY" in Settings.model_fields:
        values.setdefault("QDRANT_API_KEY", secrets.token_hex(32))
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_production_starts_with_real_secrets() -> None:
    assert _production().ENVIRONMENT == "production"


@pytest.mark.parametrize("name", DEFAULTED_SECRETS)
def test_production_refuses_a_development_default(name: str) -> None:
    default = Settings.model_fields[name].default
    with pytest.raises(ValidationError, match=name):
        _production(**{name: default})


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "postgres",
        "change-me-in-production",
        "sk_test_xxx",
        " Password ",
        # The stand-ins of the Kubernetes secret and of other examples, in any case and separator.
        "CHANGE_ME_IN_PRODUCTION",
        "CHANGE_ME",
        "change_this",
        "Change Me",
    ],
)
def test_deployed_environments_refuse_stand_in_database_passwords(
    environment: str, value: str
) -> None:
    with pytest.raises(ValidationError, match="POSTGRES_PASSWORD"):
        _production(environment, POSTGRES_PASSWORD=value)


def test_the_values_of_env_example_do_not_start_in_production() -> None:
    examples = _example_secrets()
    assert "POSTGRES_PASSWORD" in examples, "the example file lists the database password"
    for name, value in examples.items():
        with pytest.raises(ValidationError, match=name):
            _production(**{name: [value] if name == "DATA_ENCRYPTION_KEYS" else value})


@pytest.mark.parametrize("environment", ["local", "development"])
def test_development_accepts_stand_ins(environment: str) -> None:
    settings = _production(
        environment, POSTGRES_PASSWORD="postgres", POSTGRES_APP_PASSWORD="change-me-in-production"
    )
    assert environment == settings.ENVIRONMENT


@pytest.mark.parametrize(
    "value", ["CHANGE_ME_IN_PRODUCTION", "CHANGE_ME", "change_this", "change.me"]
)
def test_stand_ins_are_recognised_in_any_spelling(value: str) -> None:
    assert is_placeholder_secret(value)


def test_random_secrets_are_not_stand_ins() -> None:
    rng = _draws("random secrets are not stand-ins")
    assert not is_placeholder_secret(rng.randbytes(32).hex())
    assert not is_placeholder_secret(
        base64.urlsafe_b64encode(rng.randbytes(32)).decode().replace("x", "y")
    )


def _env_values(path: Path) -> set[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {
        line.partition("=")[2].strip() for line in lines if "=" in line and not line.startswith("#")
    }


def test_the_published_development_secrets_are_those_of_the_garage_file() -> None:
    """The backend image lacks garage/development.env: its copy must follow the file."""
    assert _env_values(GARAGE_DEVELOPMENT_ENV) == PUBLISHED_DEVELOPMENT_SECRETS


@pytest.mark.parametrize("name", [*DEPLOYED_SECRETS, *OPTIONAL_SECRETS])
@pytest.mark.parametrize("value", sorted(PUBLISHED_DEVELOPMENT_SECRETS))
def test_deployed_environments_refuse_the_published_development_secrets(
    name: str, value: str
) -> None:
    _assert_refused_by_the_rule(name, value)


@pytest.mark.parametrize("value", ["Development_Only", " DEVELOPMENT ONLY ", "development.only"])
def test_published_development_secrets_are_refused_in_any_case_and_separator(value: str) -> None:
    with pytest.raises(ValidationError, match="POSTGRES_APP_PASSWORD"):
        _production(POSTGRES_APP_PASSWORD=value)


def test_optional_secrets_may_be_left_empty() -> None:
    assert _production(**dict.fromkeys(OPTIONAL_SECRETS, "")).ENVIRONMENT == "production"


@pytest.mark.parametrize("name", [*DEPLOYED_SECRETS, *OPTIONAL_SECRETS])
@pytest.mark.parametrize(
    "value",
    [
        "1",
        "x",
        "a",
        "0" * 64,
        "ab" * 32,
        # One character short of the minimum, every character different.
        "abcdefghijklmnopqrstuvwxyz0123456789"[: MIN_DEPLOYED_SECRET_LENGTH - 1],
        # Long enough, one distinct character short of the minimum.
        ("abcdefghijklmnopqrstuvwxyz"[: MIN_DEPLOYED_SECRET_DISTINCT_CHARACTERS - 1] * 64)[:64],
    ],
)
def test_deployed_environments_refuse_weak_secrets(name: str, value: str) -> None:
    _assert_refused_by_the_rule(name, value)


def test_weak_data_encryption_keys_are_refused() -> None:
    with pytest.raises(ValidationError, match=_refused_by_the_rule("DATA_ENCRYPTION_KEYS")):
        _production(DATA_ENCRYPTION_KEYS=["0" * 64])


# Typed values long and varied enough that only the last checks of the rule refuse them: words
# (look-alike substitutions undone), published values, the project's name, runs of neighbouring
# characters, repetitions, doubled characters. Built at run time where they look like secrets
# (the pipeline's secret scan).
def _at_deployed_length(value: str) -> str:
    """Stretched with a well-known word to the deployed minimum, whatever the project name's
    length: the guess must fail the word rule, not the length rule."""
    while len(value) < MIN_DEPLOYED_SECRET_LENGTH:
        value += "-secret"
    return value


GUESSABLE_SECRETS = [
    "-".join(("password", "password", "password", "12345")),
    "_".join(("P@ssw0rd", "P@ssw0rd", "P@ssw0rd", "1234567")),
    "abcdefghijklmnopqrstuvwxyz012345",
    "0123456789abcdef0123456789abcdef",
    "qwertyuiopasdfghjklzxcvbnm123456",
    "fedcba9876543210fedcba9876543210",
    "1q2w3e4r5t6y7u8i9o0p1q2w3e4r5t6y",
    "development-only-development-only",
    _at_deployed_length(f"{PROJECT_SECRET_WORD}-production-secret-key"),
    "-".join(("Admin", "Admin", "7q2z", "Kx9w", "4r", "letmein")),
    "-".join(("s3cr3t", "s3cr3t", "s3cr3t", "key", "2025", "01")),
    "_".join(("adm1n", "adm1n", "adm1n", "adm1n", "2025!!!!")),
    "testtesttesttesttest123456789012",
    "dummydummydummy-1234567890123456",
    "changeit-changeit-changeit-chang",
    "demo-demo-demo-demo-demo-2025-01",
    # Stand-in phrases (third review).
    "your-api-key-goes-here-right-now",
    "replace_me_with_a_real_key_please",
    "insecure-dev-key-please-change-it",
    # Doubled characters (third review).
    "".join(char * 2 for char in "zyxwvu12kmpqrs34"),
    "".join(char * 2 for char in "abcd1234efgh5678"),
]
# Shorter guessable values, refused by the length alone since the minimum is 32 characters.
SHORT_GUESSABLE_SECRETS = [
    "password12345678",
    "".join(("P@ssw0rd", "123456789")),
    "-".join(("s3cr3t", "s3cr3t", "key", "01")),
    "_".join(("adm1n", "adm1n", "2025!")),
    "testtesttest12345678",
    "dummydummy123456",
    "changeit-changeit",
    "demo-demo-demo-2025",
    "1q2w3e4r5t6y7u8i9o",
    "zzyyxxwwvvuu1122",
    "aabbccdd11223344",
    "your-api-key-goes-here",
    "replace_me_with_a_real_key",
    "insecure-dev-key-please-change",
]


@pytest.mark.parametrize("value", GUESSABLE_SECRETS)
def test_guessable_secrets_are_weak(value: str) -> None:
    assert len(value) >= MIN_DEPLOYED_SECRET_LENGTH
    assert len(set(value)) >= MIN_DEPLOYED_SECRET_DISTINCT_CHARACTERS
    _assert_refused_by_the_rule("POSTGRES_APP_PASSWORD", value)


@pytest.mark.parametrize("value", SHORT_GUESSABLE_SECRETS)
def test_short_guessable_secrets_are_weak(value: str) -> None:
    _assert_refused_by_the_rule("POSTGRES_APP_PASSWORD", value)


def _strong_but_short(length: int) -> str:
    """A random value that every check of the rule but the length accepts."""
    rng = _draws(f"strong but short, {length}")
    while is_weak_secret(value := _random(_BASE62, length, rng), min_length=length):
        pass
    return value


@pytest.mark.parametrize(
    "name",
    [name for name in (*DEPLOYED_SECRETS, *OPTIONAL_SECRETS) if name not in DEPLOYED_KEY_IDS],
)
@pytest.mark.parametrize("length", [16, MIN_DEPLOYED_SECRET_LENGTH - 1])
def test_secrets_of_16_to_31_characters_are_refused(name: str, length: int) -> None:
    """The minimum is 32 for every secret but the access key ids: 16 characters, accepted
    before, are refused, with the rule's own message."""
    _assert_refused_by_the_rule(name, _strong_but_short(length))


def test_the_project_name_is_refused_in_a_secret() -> None:
    value = f"{PROJECT_SECRET_WORD}-{PROJECT_SECRET_WORD}-" + _random(
        _BASE62, 20, _draws("project name")
    )
    if len(PROJECT_SECRET_WORD) >= MIN_PROJECT_SECRET_WORD_LENGTH:
        _assert_refused_by_the_rule("POSTGRES_APP_PASSWORD", value)
    else:
        # A short name would refuse random values by chance: it is not checked.
        assert not is_weak_secret(value)


@pytest.mark.parametrize("value", ["", "x", "0" * 64, "password", "abcdefghabcdefgh"])
def test_secret_key_weak_values_are_refused_by_one_check_or_the_other(value: str) -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        _production(SECRET_KEY=value)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_switching_off_the_rate_limits_is_refused_when_deployed(environment: str) -> None:
    """Keelstone, issue 24: the switch exists for end-to-end runs on a developer's machine or
    a CI runner only."""
    with pytest.raises(ValidationError, match="RATE_LIMITS_DISABLED"):
        _production(environment, RATE_LIMITS_DISABLED=True)
    assert Settings(ENVIRONMENT="local", RATE_LIMITS_DISABLED=True).RATE_LIMITS_DISABLED


def test_secrets_at_the_minimum_strength_start() -> None:
    # 32 characters, eight distinct, few neighbours on the keyboard, no repeated piece.
    value = "aqzmwkxpzkxpmwqapxwakqmzmpaxkwzq"
    assert (len(value), len(set(value))) == (
        MIN_DEPLOYED_SECRET_LENGTH,
        MIN_DEPLOYED_SECRET_DISTINCT_CHARACTERS,
    )
    assert not is_weak_secret(value)
    names = [
        name
        for name in (*DEPLOYED_SECRETS, *OPTIONAL_SECRETS)
        if name not in ("SECRET_KEY", "LOG_REFERENCE_KEY")
    ]
    # The log reference key at the same strength, as a key of its own (it may not copy another).
    assert not is_weak_secret(value[::-1])
    values = {**dict.fromkeys(names, value), "LOG_REFERENCE_KEY": value[::-1]}
    assert _production(**values).ENVIRONMENT == "production"


def _random(alphabet: str, length: int, rng: random.Random) -> str:
    return "".join(rng.choice(alphabet) for _ in range(length))


def _draws(case: str) -> random.Random:
    """Draws seeded by the name of the case: the same values on every run (issue 19).

    The checks of the rule refuse a random value with a small chance; drawn from the system,
    a run could meet one such value and fail once in hundreds of runs, without a trace.
    """
    return random.Random(case)


_BASE62 = string.ascii_letters + string.digits
# Secrets of the generators of the project and of the providers, built at run time.
# Each takes the draws (_draws), so that a run is reproducible.
SECRET_FORMATS: dict[str, Callable[[random.Random], str]] = {
    "openssl rand -hex 32 (documented generator)": lambda rng: rng.randbytes(32).hex(),
    "make prod-local passwords (token_hex(24))": lambda rng: rng.randbytes(24).hex(),
    "32 hexadecimal digits (openssl rand -hex 16)": lambda rng: rng.randbytes(16).hex(),
    "32 random letters and digits": lambda rng: _random(_BASE62, 32, rng),
    "urlsafe token": lambda rng: base64.urlsafe_b64encode(rng.randbytes(32)).rstrip(b"=").decode(),
    "base64 of 32 bytes": lambda rng: base64.b64encode(rng.randbytes(32)).decode(),
    "stripe secret key": lambda rng: "sk_live_" + _random(_BASE62, 99, rng),
    "stripe webhook secret": lambda rng: "whsec_" + _random(_BASE62, 32, rng),
    "aws secret access key": lambda rng: _random(_BASE62 + "+/", 40, rng),
}
# Access key ids, checked with their own minimum (DEPLOYED_KEY_IDS).
KEY_ID_FORMATS: dict[str, Callable[[random.Random], str]] = {
    "garage key (make prod-local)": lambda rng: "GK" + rng.randbytes(12).hex(),
    "aws access key id": lambda rng: "AKIA" + _random(string.ascii_uppercase + "234567", 16, rng),
}
# Key ids in the generated formats, constructed (not drawn) so that each one meets a chance
# check of the rule that refused it before issue 19: ten doubled neighbours in a Garage key
# (about 4.9e-7 of the keys), "7e57" and "7357" read as "test" twice in a Garage key (about
# 1.4e-7), a six-letter well-known word in an AWS key id (about 7e-7 for all such words), seven
# different characters in all in an AWS key id (4.6e-7). Built at run time, like the values
# above, so that the secret scan does not take them for keys.
CONSTRUCTED_KEY_IDS = [
    "GK" + "77003399552288116644aebf",
    "GK" + "".join(("7e57", "7357", "c0f9a2e8b1d6d4ab")),
    "".join(("AK", "IA", "SECRET", "QZ2XW6VBNM")),
    "".join(("AK", "IA", "Q2ZWKAIZQW2IAKZQ")),
]


@pytest.mark.parametrize("fmt", sorted(SECRET_FORMATS))
def test_generated_and_provider_secrets_are_never_refused(fmt: str) -> None:
    """A real key must start: no check of the rule may refuse one by chance."""
    rng = _draws(fmt)
    refused = [
        value for value in (SECRET_FORMATS[fmt](rng) for _ in range(3000)) if is_weak_secret(value)
    ]
    assert refused == []


@pytest.mark.parametrize("fmt", sorted(KEY_ID_FORMATS))
def test_generated_and_provider_key_ids_are_never_refused(fmt: str) -> None:
    rng = _draws(fmt)
    refused = [
        value for value in (KEY_ID_FORMATS[fmt](rng) for _ in range(3000)) if is_weak_key_id(value)
    ]
    assert refused == []


@pytest.mark.parametrize("value", CONSTRUCTED_KEY_IDS)
def test_key_ids_in_a_generated_format_skip_the_chance_checks(value: str) -> None:
    """Issue 19: a key id in a format a service generates is random by construction, so the
    checks for typed values, which refuse some random values by chance, are not applied to it.
    The same value as a secret, or as a key id in no known format, is still checked."""
    assert is_generated_key_id(value)
    assert is_weak_secret(value, min_length=MIN_DEPLOYED_KEY_ID_LENGTH), "refused before issue 19"
    assert not is_weak_key_id(value)


def test_the_published_garage_key_stays_refused() -> None:
    published = next(value for value in PUBLISHED_DEVELOPMENT_SECRETS if value.startswith("GK"))
    assert is_generated_key_id(published)
    assert is_weak_key_id(published)
    assert is_weak_key_id(published.lower().replace("gk", "GK", 1))
    assert is_weak_key_id(" " + published + " ")


@pytest.mark.parametrize(
    "value",
    [
        "".join(("AK", "IA", "X" * 16)),
        "".join(("AK", "IA", "IOSFODNN7EXAMPLE")),
        "".join(("AS", "IA", "IOSFODNN7EXAMPLE")),
        "".join(("AK", "IA", "CHANGEME", "2345QZ7W")),
        "GK" + "ab" * 12,
        "GK" + "0123" * 6,
    ],
)
def test_a_stand_in_in_a_generated_format_stays_refused(value: str) -> None:
    """A typed value can match a format: too few different characters, a stand-in, the example
    of the AWS documentation."""
    assert is_generated_key_id(value)
    assert is_weak_key_id(value)


def _fewer_distinct(symbols: int, draws: int, floor: int) -> float:
    """The chance that ``draws`` uniform draws among ``symbols`` show fewer than ``floor``
    different symbols, exact (inclusion and exclusion over the symbols that appear)."""
    total = 0.0
    for k in range(1, floor):
        onto = sum((-1) ** j * math.comb(k, j) * (k - j) ** draws for j in range(k + 1))
        total += math.comb(symbols, k) * onto / symbols**draws
    return total


@pytest.mark.parametrize(("symbols", "draws"), [(16, 24), (32, 16)], ids=["garage", "aws"])
def test_the_distinct_floor_refuses_a_generated_key_id_less_than_once_in_a_billion(
    symbols: int, draws: int
) -> None:
    assert _fewer_distinct(symbols, draws, MIN_GENERATED_KEY_ID_DISTINCT_CHARACTERS) < 1e-9


# Typed values that the rule refuses as secrets and as key ids in no known format; a Garage key
# made of doubled pairs matches the Garage format and is accepted as a key id (it names the key;
# its secret, S3_SECRET_KEY, is checked as every secret).
TYPED_VALUES = {
    "doubled characters and a suffix": "".join(char * 2 for char in "zyxwvu12kmpq") + "x7",
    "a long known word": "development" + "-q7z2k9x4m1w8p3v6r5t0",
    "minio stand-in": "-".join(("minio" + "admin", "prod1")),
}


@pytest.mark.parametrize("name", sorted(TYPED_VALUES))
def test_typed_values_are_refused_as_secrets_and_as_key_ids(name: str) -> None:
    value = TYPED_VALUES[name]
    assert not is_generated_key_id(value)
    assert is_weak_secret(value)
    assert is_weak_key_id(value)


def test_a_garage_key_of_doubled_pairs_is_a_weak_secret_and_an_accepted_key_id() -> None:
    value = "GK" + "aabbccddeeff001122334455"
    assert is_weak_secret(value) and is_weak_secret(value, min_length=MIN_DEPLOYED_KEY_ID_LENGTH)
    assert not is_weak_key_id(value)


def test_doubled_characters_refuse_a_generated_secret_less_than_once_in_ten_million() -> None:
    """The chance, exact, for the shortest generated secret (openssl rand -hex 16: 32
    hexadecimal digits, 31 neighbouring pairs, each equal with probability 1/16)."""
    pairs, p = MIN_DEPLOYED_SECRET_LENGTH - 1, 1 / 16
    needed = math.ceil(_MIN_DOUBLED_SHARE * pairs)
    chance = sum(
        math.comb(pairs, k) * p**k * (1 - p) ** (pairs - k) for k in range(needed, pairs + 1)
    )
    assert chance < 1e-7


@pytest.mark.parametrize("name", sorted(DEPLOYED_KEY_IDS & set(OPTIONAL_SECRETS)))
def test_access_key_ids_have_their_own_minimum(name: str) -> None:
    key_id = KEY_ID_FORMATS["aws access key id"](_draws(name))
    assert _production(**{name: key_id}).ENVIRONMENT == "production"
    with pytest.raises(ValidationError, match=_refused_by_the_rule(name)):
        _production(
            **{name: _random(_BASE62, MIN_DEPLOYED_KEY_ID_LENGTH - 1, _draws(f"{name}, short"))}
        )


def test_a_well_known_word_inside_a_random_key_is_not_refused() -> None:
    """ "whsec_" followed by "ret" spells "secret": a small share of the key, so it starts."""
    rng = _draws("a well-known word inside a random key")
    assert not is_weak_secret("whsec_" + "ret" + _random(_BASE62, 29, rng))
    assert not is_weak_secret(_random(_BASE62, 20, rng) + "password" + _random(_BASE62, 20, rng))


@pytest.mark.parametrize(
    "vendor", ["stripe secret key", "base64 of 32 bytes", "aws secret access key"]
)
def test_three_x_inside_a_real_key_is_not_a_stand_in(vendor: str) -> None:
    value = SECRET_FORMATS[vendor](_draws(vendor))
    middle = len(value) // 2
    value = value[:middle] + "xxx" + value[middle:]
    assert not is_placeholder_secret(value)
    assert not is_weak_secret(value)


@pytest.mark.parametrize(
    "value",
    [
        "sk_test_xxx",
        "whsec_xxx",
        "re_xxx",
        "pk_test_xxx",
        "xxx",
        "XXXXXXXX",
        "pnu_" + "x" * 20,
        "token.xxxx",
    ],
)
def test_x_stand_ins_are_refused(value: str) -> None:
    assert is_placeholder_secret(value)


def test_the_deployed_secret_lists_are_the_expected_ones() -> None:
    """Written out, so that removing an entry from a list fails a test."""
    assert SECRETS_WHEN_DEPLOYED == (
        "SECRET_KEY",
        "QDRANT_API_KEY",
        "AUDIT_PSEUDONYM_KEY",
        "LOG_REFERENCE_KEY",
        "POSTGRES_PASSWORD",
        "POSTGRES_APP_PASSWORD",
        "CHANNEL_ENCRYPTION_KEY",
        "REDIS_PASSWORD",
        "ARQ_REDIS_PASSWORD",
        "PROMETHEUS_AUTH_TOKEN",
    )
    assert OPTIONAL_SECRETS_WHEN_DEPLOYED == (
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
        "S3_RAG_ACCESS_KEY",
        "S3_RAG_SECRET_KEY",
        "IDP_SHARED_SECRET",
        "SLACK_SIGNING_SECRET",
        "RESEND_API_KEY",
    )


def test_every_setting_named_like_a_secret_is_checked_or_exempted() -> None:
    """A new secret setting must join a list of the rule or be exempted with a reason."""
    from app.core.logging import is_secret_name

    accounted = {
        *SECRETS_WHEN_DEPLOYED,
        *OPTIONAL_SECRETS_WHEN_DEPLOYED,
        *SECRETS_NOT_CHECKED_WHEN_DEPLOYED,
    }
    accounted.add("DATA_ENCRYPTION_KEYS")
    unaccounted = sorted(
        name for name in Settings.model_fields if is_secret_name(name) and name not in accounted
    )
    assert unaccounted == []
    assert not set(SECRETS_NOT_CHECKED_WHEN_DEPLOYED) & {
        *SECRETS_WHEN_DEPLOYED,
        *OPTIONAL_SECRETS_WHEN_DEPLOYED,
    }
    assert all(SECRETS_NOT_CHECKED_WHEN_DEPLOYED.values()), "every exemption states its reason"


def test_the_stand_ins_of_optional_secrets_in_env_example_do_not_start() -> None:
    """A stand-in that .env.example ships for an optional secret is refused where deployed."""
    examples = _example_secrets()
    for name in [name for name in OPTIONAL_SECRETS if name in examples]:
        _assert_refused_by_the_rule(name, examples[name])


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_deployed_environments_refuse_debug(environment: str) -> None:
    with pytest.raises(ValidationError, match="DEBUG"):
        _production(environment, DEBUG=True)


@pytest.mark.skipif(
    "PROMETHEUS_AUTH_TOKEN" not in Settings.model_fields, reason="metrics are not enabled"
)
def test_deployed_metrics_need_a_token() -> None:
    """Without a token the metrics endpoint is public on the API port."""
    with pytest.raises(ValidationError, match="PROMETHEUS_AUTH_TOKEN"):
        _production(PROMETHEUS_AUTH_TOKEN="")


@pytest.mark.skipif("ALGORITHM" not in Settings.model_fields, reason="no JWT in this project")
@pytest.mark.parametrize("algorithm", ["none", "RS256", "hs256"])
def test_only_hmac_signing_algorithms_are_accepted(algorithm: str) -> None:
    with pytest.raises(ValidationError, match="ALGORITHM"):
        _production(ALGORITHM=algorithm)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_deployed_environments_refuse_long_lived_access_tokens(environment: str) -> None:
    """An access token is checked against its session only by its version: it must be short."""
    assert _production(environment, ACCESS_TOKEN_EXPIRE_MINUTES=MAX_DEPLOYED_ACCESS_TOKEN_MINUTES)
    with pytest.raises(ValidationError, match="ACCESS_TOKEN_EXPIRE_MINUTES"):
        _production(environment, ACCESS_TOKEN_EXPIRE_MINUTES=MAX_DEPLOYED_ACCESS_TOKEN_MINUTES + 1)


def test_env_example_access_token_lifetime_is_the_default_and_within_the_limit() -> None:
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    value = next(
        line.partition("=")[2] for line in lines if line.startswith("ACCESS_TOKEN_EXPIRE_MINUTES=")
    )
    assert int(value) == Settings.model_fields["ACCESS_TOKEN_EXPIRE_MINUTES"].default
    assert int(value) <= MAX_DEPLOYED_ACCESS_TOKEN_MINUTES


@pytest.mark.parametrize("document", ["ENV_VARS.md", "docs/en/guides/configuration.md"])
def test_the_documented_minimums_are_those_of_the_rule(document: str) -> None:
    text = " ".join(
        (Path(__file__).resolve().parents[2] / document).read_text(encoding="utf-8").split()
    )
    assert (
        f"at least {MIN_DEPLOYED_SECRET_LENGTH} characters, {MIN_DEPLOYED_SECRET_DISTINCT_CHARACTERS} of them different"
        in text
    )
    assert f"need {MIN_SIGNING_KEY_LENGTH} characters" in text
    assert f"need at least {MIN_DEPLOYED_KEY_ID_LENGTH} characters" in text


# asyncpg and libpq prepare these differently (SASLprep): one driver could not sign in.
NON_ASCII_DATABASE_PASSWORDS = ["x\u0300", "\u1d5b", "\u2011\u2097\u2117", "caf\u00e9"]


@pytest.mark.parametrize(
    "name",
    [
        name
        for name in ("POSTGRES_PASSWORD", "POSTGRES_APP_PASSWORD")
        if name in Settings.model_fields
    ],
)
@pytest.mark.parametrize(
    "value", [*NON_ASCII_DATABASE_PASSWORDS, "tab\there", " leading", "trailing "]
)
@pytest.mark.parametrize("environment", ["local", "production"])
def test_database_passwords_are_printable_ascii_without_surrounding_spaces(
    name: str, value: str, environment: str
) -> None:
    value = (
        value + secrets.token_hex(16) if not value.endswith(" ") else secrets.token_hex(16) + value
    )
    with pytest.raises(
        ValidationError, match=rf"{name} must (be printable ASCII|not begin or end with a space)"
    ):
        _production(environment, **{name: value})


@pytest.mark.skipif("POSTGRES_APP_USER" not in Settings.model_fields, reason="no application login")
def test_the_application_login_differs_from_the_owner() -> None:
    with pytest.raises(ValidationError, match="POSTGRES_APP_USER must differ from POSTGRES_USER"):
        _production(POSTGRES_APP_USER=Settings.model_fields["POSTGRES_USER"].default)


# --- E-mail delivery and the outbox (Keelstone, issue #14) ----------------------------------


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("provider", ["log", "console", ""])
def test_deployed_environments_refuse_the_log_email_provider(
    environment: str, provider: str
) -> None:
    """The log provider delivers nothing and writes each e-mail's text, links included, to the logs."""
    with pytest.raises(ValidationError, match="EMAIL_PROVIDER must be one of"):
        _production(environment, EMAIL_PROVIDER=provider)


def test_development_may_use_the_log_email_provider() -> None:
    assert (
        Settings(_env_file=None, ENVIRONMENT="local", EMAIL_PROVIDER="log").EMAIL_PROVIDER == "log"
    )  # type: ignore[call-arg]


def test_the_outbox_retention_is_a_bounded_setting() -> None:
    assert Settings.model_fields["OUTBOX_RETENTION_DAYS"].default == 7
    with pytest.raises(ValidationError, match="OUTBOX_RETENTION_DAYS"):
        _production(OUTBOX_RETENTION_DAYS=0)


def test_the_deletion_grace_period_is_a_bounded_setting() -> None:
    """Keelstone (issue #13): 30 days by default, 0 purges at once, never negative."""
    assert Settings.model_fields["ACCOUNT_DELETION_GRACE_DAYS"].default == 30
    assert _production(ACCOUNT_DELETION_GRACE_DAYS=0).ACCOUNT_DELETION_GRACE_DAYS == 0
    with pytest.raises(ValidationError, match="ACCOUNT_DELETION_GRACE_DAYS"):
        _production(ACCOUNT_DELETION_GRACE_DAYS=-1)


@pytest.mark.parametrize("name", ["AUDIT_PSEUDONYM_KEY", "LOG_REFERENCE_KEY"])
def test_the_pseudonym_and_log_reference_keys_need_their_length_in_every_environment(
    name: str,
) -> None:
    short = secrets.token_hex(MIN_SIGNING_KEY_LENGTH // 2 - 1)
    with pytest.raises(ValidationError, match=f"{name} must be at least"):
        _production("local", **{name: short})


def _turn_worker(**overrides: object) -> Settings:
    """A deployed turn worker with the secrets it receives, and the defaults of the others."""
    values: dict[str, object] = {
        "ENVIRONMENT": "production",
        "APP_PROCESS": "turn_worker",
        "LOG_REFERENCE_KEY": secrets.token_hex(32),
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "POSTGRES_APP_PASSWORD": secrets.token_hex(24),
        "DATA_ENCRYPTION_KEYS": [secrets.token_hex(32)],
        "CORS_ORIGINS": ["https://app.example.com"],
        **overrides,
    }
    if "QDRANT_API_KEY" in Settings.model_fields:
        values.setdefault("QDRANT_API_KEY", secrets.token_hex(32))
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_a_deployed_turn_worker_starts_without_the_secrets_it_does_not_receive() -> None:
    """Record 0006: the worker gets no signing key, e-mail provider or OAuth client secret, so
    their development defaults stay in its settings, unused, and do not stop its start."""
    _turn_worker()
    # The same values stop the API.
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        _turn_worker(APP_PROCESS="api")


@pytest.mark.parametrize("name", ["POSTGRES_APP_PASSWORD", "LOG_REFERENCE_KEY"])
def test_a_deployed_turn_worker_refuses_a_weak_secret_it_receives(name: str) -> None:
    with pytest.raises(ValidationError, match=name):
        _turn_worker(**{name: "change-me-in-production-use-openssl-rand-hex-32"})


def test_a_deployed_turn_worker_refuses_every_read_of_the_signing_key() -> None:
    """Its value there would be the published default: a read raises instead of signing or
    hashing with it, getattr with a default included."""
    worker = _turn_worker()
    with pytest.raises(RuntimeError, match="SECRET_KEY is not given to the turn worker"):
        _ = worker.SECRET_KEY
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        getattr(worker, "SECRET_KEY", None)
    # The API, and the worker in development, read it as before.
    assert _production().SECRET_KEY
    assert _turn_worker(ENVIRONMENT="local").SECRET_KEY


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("process", ["api", "turn_worker"])
@pytest.mark.parametrize("other", ["SECRET_KEY", "AUDIT_PSEUDONYM_KEY", "DATA_ENCRYPTION_KEYS"])
def test_the_log_reference_key_is_a_key_of_its_own(
    environment: str, process: str, other: str
) -> None:
    """A copy of another key would give it to every process that logs, the turn worker included."""
    shared = secrets.token_hex(32)
    value: object = [secrets.token_hex(32), shared] if other == "DATA_ENCRYPTION_KEYS" else shared
    with pytest.raises(ValidationError, match=f"LOG_REFERENCE_KEY must differ from {other}"):
        _production(environment, APP_PROCESS=process, LOG_REFERENCE_KEY=shared, **{other: value})


def test_log_references_do_not_survive_a_copied_signing_key() -> None:
    """The label changed with the key: a copy of SECRET_KEY does not give the old references."""
    import hashlib
    import hmac

    from app.core import log_privacy

    old_key = hmac.new(b"x" * 32, b"keelstone:log-reference:v1", hashlib.sha256).digest()
    assert log_privacy.KEYED_REF_LABEL != b"keelstone:log-reference:v1"
    assert log_privacy._key("x" * 32) != old_key


@pytest.mark.parametrize("character", ["@", "/", ":", " ", "%", "#"])
def test_a_deployed_redis_password_holds_url_safe_characters_only(character: str) -> None:
    """REDIS_URL carries the password unquoted: a character outside the set would change it."""
    password = secrets.token_hex(16) + character + secrets.token_hex(16)
    with pytest.raises(ValidationError, match="REDIS_PASSWORD may hold only the characters"):
        _production(REDIS_PASSWORD=password)
    assert _production(REDIS_PASSWORD=secrets.token_hex(32)).REDIS_PASSWORD
    assert _production("local", REDIS_PASSWORD=password).REDIS_PASSWORD == password
