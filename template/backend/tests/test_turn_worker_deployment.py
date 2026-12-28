"""The deployment of the turn worker (Keelstone, record 0006, Operations).

Every manifest gives the worker the secrets of ``TURN_WORKER_SECRETS`` and no other; the
settings its code reads are among them; a deployed worker starts without the others; and its
grace period covers the time budget the manifest pins next to it.
"""

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.config import TURN_WORKER_SECRETS, Settings, settings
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


def _secret_names() -> set[str]:
    """The secrets backend/.env may hold: the settings and the variables of .env.example."""
    names = set(Settings.model_fields)
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        name = line.lstrip("# ").split("=", 1)[0]
        if "=" in line and name.isupper():
            names.add(name)
    return {name for name in names if is_secret_name(name)}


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
    assert "./backend/.env" in worker["env_file"]
    environment = _environment(worker)
    assert environment["APP_PROCESS"] == "turn_worker"
    assert environment["ENVIRONMENT"] == "production"
    universe = _secret_names()
    withheld = {name for name, value in environment.items() if value == ""}
    set_here = {name for name, value in environment.items() if value and is_secret_name(name)}
    received = (universe - withheld) | set_here
    assert received == {name for name in universe if name in TURN_WORKER_SECRETS}
    assert not received & NEVER_RECEIVED


def test_kubernetes_gives_the_worker_its_secrets_only() -> None:
    if not KUBERNETES.is_dir():
        pytest.skip("generated without Kubernetes manifests")
    (container,) = _kubernetes_worker()["spec"]["template"]["spec"]["containers"]
    assert container["command"] == COMMAND.split()
    # The ConfigMap whole, which holds no secret, and the Secret key by key.
    assert all("secretRef" not in source for source in container["envFrom"])
    config = next(yaml.safe_load_all((KUBERNETES / "configmap.yaml").read_text(encoding="utf-8")))
    assert not [name for name in config["data"] if is_secret_name(name)]
    keys = {
        entry["name"]: entry["valueFrom"]["secretKeyRef"]["key"]
        for entry in container["env"]
        if "secretKeyRef" in entry.get("valueFrom", {})
    }
    assert sorted(keys) == sorted(TURN_WORKER_SECRETS)
    # Each from its own key, ARQ's password from the Redis one; never a key it must not receive.
    assert {name for name, key in keys.items() if key != name} <= {"ARQ_REDIS_PASSWORD"}
    assert not set(keys.values()) & NEVER_RECEIVED
    assert set(keys.values()) <= set(TURN_WORKER_SECRETS)
    assert {entry["name"]: entry.get("value") for entry in container["env"]}["APP_PROCESS"] == "turn_worker"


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


def test_the_code_of_the_worker_reads_only_the_secrets_it_receives() -> None:
    """Every module the worker process imports, read for ``settings.<secret>``."""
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
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "settings"
                and is_secret_name(node.attr)
                and node.attr not in TURN_WORKER_SECRETS
            ):
                reads.setdefault(module, set()).add(node.attr)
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


@pytest.mark.anyio
async def test_the_api_refuses_the_process_setting_of_the_turn_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker's setting would spare the API the checks of the secrets it holds."""
    from app.main import app, lifespan

    monkeypatch.setattr(settings, "APP_PROCESS", "turn_worker")
    with pytest.raises(RuntimeError, match="APP_PROCESS"):
        async with lifespan(app):
            pass
