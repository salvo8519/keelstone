"""The deployment of the turn worker (Keelstone, record 0006, Operations).

Every manifest gives the worker the secrets of ``TURN_WORKER_SECRETS`` and no other; the
settings its code reads are among them; a deployed worker starts without the others; and its
grace period covers the time budget the manifest pins next to it.
"""

import ast
import json
import re
import subprocess
import sys
import typing
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import AliasChoices, AliasPath, BaseModel, Field, SecretBytes, SecretStr
from pydantic.fields import FieldInfo

from app.core.config import TURN_WORKER_SECRETS, Settings
from app.core.logging import is_secret_name
from app.core.turns import TURN_CANCEL_GRACE_SECONDS

BACKEND = Path(__file__).resolve().parents[1]
PROJECT = BACKEND.parent
ENV_EXAMPLE = BACKEND / ".env.example"
PRODUCTION = PROJECT / "docker-compose.prod.yml"
DEVELOPMENT = (PROJECT / "docker-compose.yml", PROJECT / "docker-compose.dev.yml")
KUBERNETES = PROJECT / "kubernetes"
COMMAND = "python -m app.worker.turn_worker"
# Never given to the worker (record 0006): the token signing key, the e-mail provider and the
# OAuth client secrets.
NEVER_RECEIVED = {"SECRET_KEY", "SMTP_PASSWORD", "RESEND_API_KEY", "GOOGLE_CLIENT_SECRET"}
# Modules the worker imports that read a secret it does not receive, each with the reason the
# worker never runs the code that reads it. A new one fails the test until it is listed here or
# the secret joins TURN_WORKER_SECRETS.
IMPORTED_NOT_RUN = {
    "app.core.crypto": "SECRET_KEY outside a deployed turn worker only (_keys)",
    "app.core.security": "issues and reads session tokens: requests of the API",
    "app.repositories.conversation_share": "hashes the tokens of shared conversations: the API",
    "app.repositories.invitation": "hashes the tokens of invitations: the API",
}


# The settings of a connection the worker opens: each must reach it in every manifest.
CONNECTION_SETTINGS = {
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_APP_PASSWORD",
    "REDIS_HOST",
    "REDIS_PORT",
    "REDIS_PASSWORD",
} | ({"QDRANT_HOST", "QDRANT_PORT", "QDRANT_API_KEY"} if "QDRANT_HOST" in Settings.model_fields else set())


def _alias_names(field: FieldInfo) -> set[str]:
    names = set()
    for alias in (field.alias, field.validation_alias):
        choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
        for choice in choices:
            if isinstance(choice, str):
                names.add(choice)
            elif isinstance(choice, AliasPath):
                names |= {part for part in choice.path if isinstance(part, str)}
    return names


def _is_secret_field(name: str, field: FieldInfo, seen: frozenset[type] = frozenset()) -> bool:
    """Named as a secret, under its name or an alias, or typed as one, or holding one."""
    return any(is_secret_name(each) for each in {name} | _alias_names(field)) or _holds_a_secret(
        field.annotation, seen
    )


def _holds_a_secret(annotation: Any, seen: frozenset[type] = frozenset()) -> bool:
    """A type that is a secret (SecretStr, SecretBytes) or has one inside: a model, in a list or
    an optional say, one of whose fields is a secret."""
    if annotation in (SecretStr, SecretBytes):
        return True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel) and annotation not in seen:
        return any(
            _is_secret_field(name, field, seen | {annotation}) for name, field in annotation.model_fields.items()
        )
    return any(_holds_a_secret(argument, seen) for argument in typing.get_args(annotation))


# The settings that hold a secret: named as one (or aliased so), typed as one, or holding a model
# with one (OIDC_PROVIDERS and the client_secret of each provider), derived from the settings.
SECRET_SETTINGS = {name for name, field in Settings.model_fields.items() if _is_secret_field(name, field)}


def _example_names() -> set[str]:
    names = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        name = line.lstrip("# ").split("=", 1)[0]
        if "=" in line and name.isupper():
            names.add(name)
    return names


def _secret_names() -> set[str]:
    """The secrets backend/.env may hold: those of the settings and the variables of
    .env.example named as one."""
    return SECRET_SETTINGS | {name for name in _example_names() if is_secret_name(name)}


def test_a_setting_holding_a_model_with_a_secret_is_a_secret() -> None:
    class Provider(BaseModel):
        client_id: str = ""
        client_secret: str = ""

    class Outer(BaseModel):
        providers: list[Provider] = []

    class Typed(BaseModel):
        value: SecretStr | None = None

    class Aliased(BaseModel):
        value: str = Field(default="", validation_alias=AliasChoices("value", "api_token"))

    assert _holds_a_secret(list[Provider]) and _holds_a_secret(Outer | None)
    assert _holds_a_secret(list[Typed]) and _holds_a_secret(SecretBytes) and _holds_a_secret(Aliased)
    assert not _holds_a_secret(list[str])
    if "OIDC_PROVIDERS" in Settings.model_fields:
        assert "OIDC_PROVIDERS" in SECRET_SETTINGS


def _environment(service: dict[str, Any]) -> dict[str, str]:
    environment = service.get("environment") or []
    if isinstance(environment, dict):
        return {name: "" if value is None else str(value) for name, value in environment.items()}
    return dict(entry.split("=", 1) for entry in environment)


def _compose_worker(path: Path) -> dict[str, Any]:
    service: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]["turn_worker"]
    return service


def _kubernetes_worker() -> dict[str, Any]:
    for document in yaml.safe_load_all((KUBERNETES / "deployment.yaml").read_text(encoding="utf-8")):
        if document and document["metadata"]["name"].endswith("-turn-worker"):
            return dict(document)
    raise AssertionError("no turn worker Deployment")


def test_the_list_holds_no_secret_the_worker_must_not_receive() -> None:
    assert not NEVER_RECEIVED & set(TURN_WORKER_SECRETS)
    assert {"POSTGRES_APP_PASSWORD", "REDIS_PASSWORD", "DATA_ENCRYPTION_KEYS"} <= set(TURN_WORKER_SECRETS)


def test_the_production_stack_gives_the_worker_its_secrets_only() -> None:
    """backend/.env, with every other secret set to an empty value, which the settings read as
    unset; and the secrets the service sets itself."""
    worker = _compose_worker(PRODUCTION)
    assert worker["command"] == COMMAND
    # Exactly these files: any other could carry a secret past the withheld entries.
    storage = PROJECT / "garage" / "storage.env"
    assert worker["env_file"] == ["./backend/.env", *(["./garage/storage.env"] if storage.exists() else [])]
    if storage.exists():
        assert not {name for name in _assigned(storage) if name in _secret_names()}
    environment = _environment(worker)
    assert environment["APP_PROCESS"] == "turn_worker"
    assert environment["ENVIRONMENT"] == "production"
    universe = _secret_names()
    withheld = {name for name, value in environment.items() if value == ""}
    set_here = {name for name, value in environment.items() if value and is_secret_name(name)}
    received = (universe - withheld) | set_here
    assert received == {name for name in universe if name in TURN_WORKER_SECRETS}
    assert not received & NEVER_RECEIVED
    # No entry brings a withheld secret back under another name (``X=${SECRET_KEY}``): every
    # secret a value interpolates is one of the worker's.
    for name, value in environment.items():
        interpolated = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", value))
        assert not {each for each in interpolated if each in universe and each not in TURN_WORKER_SECRETS}, name
    # Every connection it opens is configured, from backend/.env or the service.
    assert CONNECTION_SETTINGS <= (_example_names() - withheld) | set(environment)


def _assigned(path: Path) -> set[str]:
    return {line.split("=", 1)[0] for line in path.read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#")}


def test_kubernetes_gives_the_worker_its_secrets_only() -> None:
    if not KUBERNETES.is_dir():
        pytest.skip("generated without Kubernetes manifests")
    (container,) = _kubernetes_worker()["spec"]["template"]["spec"]["containers"]
    assert container["command"] == COMMAND.split()
    config = next(yaml.safe_load_all((KUBERNETES / "configmap.yaml").read_text(encoding="utf-8")))
    secret = next(yaml.safe_load_all((KUBERNETES / "secret.yaml").read_text(encoding="utf-8")))
    # The ConfigMap of the application whole, and nothing else in bulk.
    assert container["envFrom"] == [{"configMapRef": {"name": config["metadata"]["name"]}}]
    # It holds no secret, OIDC_PROVIDERS included: those belong in the Secret.
    assert not set(config["data"]) & _secret_names()
    # Each entry a literal or a key of the Secret: one of the worker's secrets, or a connection
    # setting the Secret keeps (the owner login).
    kept_in_secret = {name for name in secret["stringData"] if name not in _secret_names()}
    keys = {}
    for entry in container["env"]:
        assert set(entry) in ({"name", "value"}, {"name", "valueFrom"}), entry
        if "value" in entry:  # a literal: never a secret
            assert not is_secret_name(entry["name"]) and entry["name"] not in _secret_names(), entry
        if "valueFrom" in entry:
            (source,) = entry["valueFrom"].items()
            assert source[0] == "secretKeyRef" and source[1]["name"] == secret["metadata"]["name"], entry
            keys[entry["name"]] = source[1]["key"]
    assert sorted(set(keys) - kept_in_secret) == sorted(TURN_WORKER_SECRETS)
    assert set(keys) & kept_in_secret <= {"POSTGRES_USER"}
    # Each from its own key, ARQ's password from the Redis one; never a key it must not receive.
    assert {name for name, key in keys.items() if key != name} <= {"ARQ_REDIS_PASSWORD"}
    assert not set(keys.values()) & NEVER_RECEIVED
    assert set(keys.values()) <= set(TURN_WORKER_SECRETS) | kept_in_secret
    assert {entry["name"]: entry.get("value") for entry in container["env"]}["APP_PROCESS"] == "turn_worker"
    # Every connection it opens is configured.
    assert CONNECTION_SETTINGS <= set(config["data"]) | {entry["name"] for entry in container["env"]}


@pytest.mark.parametrize("path", DEVELOPMENT, ids=lambda path: path.name)
def test_the_development_stacks_run_the_worker_with_development_settings(path: Path) -> None:
    """In development the worker reads backend/.env whole, as the other processes do: its secrets
    are development values, and the production stack is the one that withholds."""
    worker = _compose_worker(path)
    assert worker["command"] == COMMAND
    environment = _environment(worker)
    assert environment["APP_PROCESS"] == "turn_worker"
    assert environment["DEBUG"] == "true" and "ENVIRONMENT" not in environment


_IMPORTED = (
    "import json, sys, app.worker.turn_worker; "
    "print(json.dumps(sorted(name for name in sys.modules if name.startswith('app.'))))"
)


def _settings_reads(tree: ast.AST) -> set[str]:
    """The settings a module reads: ``settings.X``, ``config.settings.X``, ``getattr(settings,
    "X")``, and the same through a name bound to the settings (an import alias, an assignment)."""
    holders = {"settings"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "app.core.config":
            holders |= {alias.asname for alias in node.names if alias.name == "settings" and alias.asname}
        elif isinstance(node, ast.Assign) and _is_holder(node.value, holders):
            holders |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    reads = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_holder(node.value, holders):
            reads.add(node.attr)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and _is_holder(node.args[0], holders)
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            reads.add(node.args[1].value)
    return reads


def _is_holder(node: ast.AST, holders: set[str]) -> bool:
    return (isinstance(node, ast.Name) and node.id in holders) or (
        isinstance(node, ast.Attribute) and node.attr == "settings"
    )


@pytest.mark.parametrize(
    "source",
    [
        "from app.core.config import settings\nsettings.SECRET_KEY",
        "from app.core.config import settings as cfg\ncfg.SECRET_KEY",
        "from app.core.config import settings\ns = settings\ns.SECRET_KEY",
        "from app.core import config\nconfig.settings.SECRET_KEY",
        "from app.core.config import settings\ngetattr(settings, 'SECRET_KEY', None)",
    ],
)
def test_every_way_of_reading_a_setting_is_seen(source: str) -> None:
    assert "SECRET_KEY" in _settings_reads(ast.parse(source))


def test_the_code_of_the_worker_reads_only_the_secrets_it_receives() -> None:
    """Every module the worker process imports, read for its secret settings."""
    result = subprocess.run(
        [sys.executable, "-c", _IMPORTED], cwd=BACKEND, capture_output=True, text=True, check=True
    )
    modules = json.loads(result.stdout.strip().splitlines()[-1])
    assert "app.worker.turn_worker" in modules
    reads: dict[str, set[str]] = {}
    for module in modules:
        if module == "app.core.config":  # the settings themselves
            continue
        base = BACKEND / Path(*module.split("."))
        path = base.with_suffix(".py") if base.with_suffix(".py").exists() else base / "__init__.py"
        if not path.exists():  # a namespace package: no code of its own
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name in _settings_reads(tree):
            if (is_secret_name(name) or name in SECRET_SETTINGS) and name not in TURN_WORKER_SECRETS:
                reads.setdefault(module, set()).add(name)
    unexplained = {module: sorted(names) for module, names in reads.items() if module not in IMPORTED_NOT_RUN}
    assert unexplained == {}


def _grace_periods() -> dict[str, tuple[float, float]]:
    """(grace period, pinned time budget) of the worker in each manifest."""
    periods = {}
    for path in (PRODUCTION, *DEVELOPMENT):
        worker = _compose_worker(path)
        grace = float(str(worker["stop_grace_period"]).removesuffix("s"))
        periods[path.name] = (grace, float(_environment(worker)["AGENT_TURN_TIME_BUDGET_SECONDS"]))
    if KUBERNETES.is_dir():
        pod = _kubernetes_worker()["spec"]["template"]["spec"]
        env = {entry["name"]: entry.get("value") for entry in pod["containers"][0]["env"]}
        periods["kubernetes"] = (
            float(pod["terminationGracePeriodSeconds"]),
            float(env["AGENT_TURN_TIME_BUDGET_SECONDS"]),
        )
    return periods


def test_the_grace_period_covers_the_time_budget_and_the_cancel_grace() -> None:
    """The budget pinned on the worker, the cancel grace, and a margin that covers the second wait
    for agents that ignored their cancellation: one value in every manifest (copier.yml)."""
    periods = _grace_periods()
    assert len(set(periods.values())) == 1, periods
    grace, budget = next(iter(periods.values()))
    assert budget == Settings.model_fields["AGENT_TURN_TIME_BUDGET_SECONDS"].default
    margin = grace - budget - TURN_CANCEL_GRACE_SECONDS
    assert margin > TURN_CANCEL_GRACE_SECONDS, periods
