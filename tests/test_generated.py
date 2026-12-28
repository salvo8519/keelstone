"""End-to-end test: render the default project and run its own checks and test suites."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from affected import TYPE_CHECKED_ANSWERS, backend_tests_from_env
from conftest import ROOT, RUFF_COMMAND, Render
from test_docs_site import assert_inter_is_served, google_font_references

pytestmark = pytest.mark.generated

# As the generated CI and the backend image install: from uv.lock only, which fails on drift.
SYNC = ["uv", "sync", "--locked", "--quiet"]
# The lint of the generated Makefile and pipelines, run from the project root: every Python
# file, no paths, so the migrations and scripts/ are linted too (RUFF_COMMAND in conftest.py,
# test_lint_covers_the_whole_project in tests/test_render.py).
RUFF_CHECK = [*RUFF_COMMAND.split(), "check"]
RUFF_FORMAT_CHECK = [*RUFF_COMMAND.split(), "format", "--check"]
# A test of a generated project that runs longer than this is taken for a hang: pytest dumps the
# stack of every thread and ends the run, so the check fails and names where it hung, before the
# job reaches its timeout and loses its log (#162). The slowest test takes about 25 seconds.
HANG_SECONDS = 300
# Every pytest run of a generated project (tests/test_generated_hang.py).
PYTEST = [
    "uv",
    "run",
    "pytest",
    "-q",
    "-p",
    "no:cacheprovider",
    "-o",
    f"faulthandler_timeout={HANG_SECONDS}",
    "-o",
    "faulthandler_exit_on_timeout=true",
]


def _run(command: list[str], cwd: Path) -> str:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    # The stderr of a hang holds the stack of every thread (HANG_SECONDS).
    output = result.stdout[-4000:] + result.stderr[-8000:]
    assert result.returncode == 0, f"{' '.join(command)} failed in {cwd}:\n{output}"
    return result.stdout


def test_default_project_backend_passes_its_checks(render: Render) -> None:
    """Lint, types, message catalogs and the backend test suite (PostgreSQL tests included)."""
    backend = render({"project_name": "acme_service"}) / "backend"
    _run(SYNC, backend)
    _run(RUFF_CHECK, backend.parent)
    _run(RUFF_FORMAT_CHECK, backend.parent)
    # The type check of the generated CI (lint job): a break of it once reached a release.
    _run(["uv", "run", "ty", "check"], backend)
    _run(["uv", "run", "python", "-m", "app.core.i18n_catalog", "check"], backend)
    # -rfEs: the short summary names every failure, error and skip, so a failing test is named
    # even when the output is cut to its end.
    pytest = [*PYTEST, "-rfEs"]
    selected = backend_tests_from_env()  # the pull request gate (scripts/affected.py)
    if selected is None:
        # With coverage, as the generated CI runs it: its threshold (fail_under) is a gate too.
        summary = _run([*pytest, "--cov=app", "--cov-report="], backend)
    else:
        # The selection comes from the template: files rendered only with other answers are not
        # in this project, and their type check is the answers check.
        present = [test for test in selected if (backend / test).is_file()]
        if not present:
            return
        summary = _run([*pytest, *present], backend)
    # The PostgreSQL tests (row level security, API keys, migrations) skip themselves without a
    # database; here a skip means the check did not run.
    assert "skipped" not in summary.splitlines()[-1], summary[-3000:]


def _answers_id(answers: dict[str, object]) -> str:
    return "-".join(map(str, answers.values()))


@pytest.mark.parametrize("answers", TYPE_CHECKED_ANSWERS, ids=_answers_id)
def test_other_answers_pass_lint_and_type_checks(
    render: Render, answers: dict[str, object]
) -> None:
    backend = render({"project_name": "acme_service", **answers}) / "backend"
    _run(SYNC, backend)
    # The application imports with the locked versions: a dependency release that breaks an
    # import (pydantic-ai-harness 1.0 under pydantic-deep 0.3) fails here, not in a new project.
    _run(["uv", "run", "python", "-c", "import app.main"], backend)
    _run(RUFF_CHECK, backend.parent)
    _run(RUFF_FORMAT_CHECK, backend.parent)
    _run(["uv", "run", "ty", "check"], backend)
    # Every setting rendered with these answers has an effect (issue 84), and every agent
    # framework says who its turns run for (block C): seconds, no database but for pgvector.
    quick = ["tests/test_settings.py", "tests/test_agent_principal.py"]
    if answers.get("vector_database", "qdrant") != "none":
        # The dimension of the embeddings, from the model or the setting, never guessed (#121).
        quick.append("tests/test_embedding_dimensions.py")
    if answers.get("vector_database") == "pgvector":
        # A document ingested and found with the answer's embedding provider (#121).
        quick.append("tests/test_pgvector_ingestion_postgres.py")
    _run([*PYTEST, *quick], backend)


# The agent tests of Pydantic Deep: history across turns and resumed conversations (#92); and
# the equivalence of its migrated and test schemas, which have the rules of projects (#108).
PYDANTIC_DEEP_TESTS = [
    "tests/test_pydantic_deep_history.py",
    "tests/test_conversation_resume.py",
    "tests/test_schema_equivalence_postgres.py",
    # The admission of a durable turn refuses a conversation of a project (#132): only these
    # answers have projects.
    "tests/test_turn_admission_postgres.py",
]


def test_pydantic_deep_agent_keeps_its_history(render: Render) -> None:
    """The tests of Pydantic Deep that only a run of its answers reaches: the agent, the schema
    equivalence with the rules of projects, and the admission of a turn with projects."""
    answers = next(a for a in TYPE_CHECKED_ANSWERS if a.get("ai_framework") == "pydantic_deep")
    backend = render({"project_name": "acme_service", **answers}) / "backend"
    _run(SYNC, backend)
    summary = _run([*PYTEST, *PYDANTIC_DEEP_TESTS], backend)
    # None of these may skip: the agent tests always run, and the schema equivalence needs
    # PostgreSQL, so a skip would mean it did not run.
    assert "skipped" not in summary.splitlines()[-1], summary[-3000:]


def test_pydantic_deep_agent_survives_a_lock_upgrade(render: Render, tmp_path: Path) -> None:
    """The bounds of the template hold after `uv lock --upgrade` at today's index.

    Renovate lock maintenance, copier update and a moved cutoff all reach the newest releases the
    bounds allow; pydantic-ai-harness 0.83 broke resumed conversations of pydantic-deep 0.3 (#92).
    """
    answers = next(a for a in TYPE_CHECKED_ANSWERS if a.get("ai_framework") == "pydantic_deep")
    backend = render({"project_name": "acme_service", **answers}) / "backend"
    upgraded = tmp_path / "backend"
    shutil.copytree(backend, upgraded, ignore=shutil.ignore_patterns(".venv", "__pycache__"))
    _run(["uv", "lock", "--quiet", "--upgrade"], upgraded)
    _run(SYNC, upgraded)
    _run([*PYTEST, *PYDANTIC_DEEP_TESTS], upgraded)


# Run in the generated backend: each secret of the Kubernetes manifest, alone on top of real
# values, must stop a production start. Prints the names that started anyway.
_K8S_SECRET_PROBE = """
import json, secrets, sys
from pydantic import ValidationError
from app.core.config import OPTIONAL_SECRETS_WHEN_DEPLOYED, SECRETS_WHEN_DEPLOYED, Settings

shipped = json.load(sys.stdin)
real = {n: secrets.token_hex(32) for n in SECRETS_WHEN_DEPLOYED if n in Settings.model_fields}
real |= {"DATA_ENCRYPTION_KEYS": [secrets.token_hex(32)], "CORS_ORIGINS": ["https://a.example"]}
checked = [*SECRETS_WHEN_DEPLOYED, *OPTIONAL_SECRETS_WHEN_DEPLOYED, "DATA_ENCRYPTION_KEYS"]
started = []
for name in [name for name in checked if name in shipped]:
    value = [shipped[name]] if name == "DATA_ENCRYPTION_KEYS" else shipped[name]
    try:
        Settings(_env_file=None, ENVIRONMENT="production", **{**real, name: value})
    except ValidationError:
        continue
    started.append(name)
print(json.dumps({"checked": [name for name in checked if name in shipped], "started": started}))
"""


def test_kubernetes_secret_stand_ins_do_not_start_in_production(render: Render) -> None:
    """The values of kubernetes/secret.yaml, deployed unchanged, are refused (Keelstone)."""
    project = render({"project_name": "acme_service"})
    backend = project / "backend"
    shipped = yaml.safe_load((project / "kubernetes" / "secret.yaml").read_text(encoding="utf-8"))
    _run(SYNC, backend)
    result = subprocess.run(
        ["uv", "run", "python", "-c", _K8S_SECRET_PROBE],
        cwd=backend,
        input=json.dumps(shipped["stringData"]),
        capture_output=True,
        text=True,
        check=True,
    )
    outcome = json.loads(result.stdout.strip().splitlines()[-1])
    expected = {
        "SECRET_KEY",
        "POSTGRES_PASSWORD",
        "REDIS_PASSWORD",
        "PROMETHEUS_AUTH_TOKEN",
        "S3_SECRET_KEY",
    }
    assert expected <= set(outcome["checked"])
    assert outcome["started"] == [], outcome


# Run in the generated backend: the secrets written by `make prod-local` start production.
_PROD_LOCAL_PROBE = """
import json, sys
from app.core.config import Settings

generated = json.load(sys.stdin)
values = {name: value for name, value in generated.items() if name in Settings.model_fields}
values["DATA_ENCRYPTION_KEYS"] = values["DATA_ENCRYPTION_KEYS"].split(",")
Settings(_env_file=None, ENVIRONMENT="production", CORS_ORIGINS=["https://a.example"], **values)
print(json.dumps(sorted(values)))
"""


def test_prod_local_secrets_start_in_production(render: Render) -> None:
    """Every secret `make prod-local` generates passes the deployed-secret rule (Keelstone)."""
    project = render({"project_name": "acme_service"})
    backend = project / "backend"
    _run(["make", "-s", ".env.prod-local"], project)
    generated = dict(
        line.split("=", 1)
        for line in (project / ".env.prod-local").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    )
    _run(SYNC, backend)
    result = subprocess.run(
        ["uv", "run", "python", "-c", _PROD_LOCAL_PROBE],
        cwd=backend,
        input=json.dumps(generated),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    checked = set(json.loads(result.stdout.strip().splitlines()[-1]))
    assert {"SECRET_KEY", "POSTGRES_PASSWORD", "S3_ACCESS_KEY", "S3_SECRET_KEY"} <= checked
    assert "QDRANT_API_KEY" in checked, "the key Qdrant runs with in production"


def test_default_project_frontend_passes_its_checks(render: Render) -> None:
    """The official React frontend: Biome, translations, unit tests, tsc and Vite against the
    Keelstone API."""
    frontend = render({"project_name": "acme_service"}) / "frontend"
    _run(["bun", "install"], frontend)
    _run(["bunx", "biome", "check", "./"], frontend)
    _run(["bun", "run", "i18n:check"], frontend)
    _run(["bun", "run", "test:unit"], frontend)
    _run(["bun", "run", "build"], frontend)


def test_default_project_documentation_builds(render: Render) -> None:
    """Zensical site of the generated project: reference from the code, strict build."""
    project = render({"project_name": "acme_service"})
    _run(SYNC, project / "backend")
    _run(["make", "openapi"], project)
    _run(["make", "docs-check"], project)
    _run(["make", "docs"], project)
    assert (project / "site" / "openapi.json").read_bytes() == (
        project / "openapi" / "openapi.json"
    ).read_bytes(), "the site publishes the contract"
    for lang in ("en", "it"):
        site = project / "site" / ("" if lang == "en" else lang)
        api = (site / "reference" / "api" / "index.html").read_text(encoding="utf-8")
        assert "/api/v1/api-keys" in api
        settings = (site / "reference" / "settings" / "index.html").read_text(encoding="utf-8")
        assert "SECRET_KEY" in settings
        assert_inter_is_served(site)
    assert google_font_references(project / "site") == [], "the site loads no Google Fonts"


def test_default_project_api_contract(render: Render) -> None:
    """openapi/openapi.json: the same on every export, and the committed client matches it."""
    project = render({"project_name": "acme_service"})
    backend, frontend = project / "backend", project / "frontend"
    _run(SYNC, backend)
    _run(["make", "openapi"], project)
    _run(["make", "openapi-check"], project)
    client = frontend / "src" / "client"
    committed = {path.name: path.read_bytes() for path in sorted(client.glob("*.ts"))}
    _run(["bun", "install"], frontend)
    _run(["bun", "run", "generate-client"], frontend)
    _run(["bun", "run", "lint"], frontend)
    regenerated = {path.name: path.read_bytes() for path in sorted(client.glob("*.ts"))}
    stale = sorted(
        name
        for name in committed.keys() | regenerated.keys()
        if committed.get(name) != regenerated.get(name)
    )
    assert stale == [], f"the template's frontend client is out of date: {stale}"


def test_default_project_compose_stacks_are_valid(render: Render) -> None:
    """Every Compose stack resolves, and the local production rehearsal is production-like."""
    project = render({"project_name": "acme_service"})
    _run(["cp", "backend/.env.example", "backend/.env"], project)
    _run(["make", "-s", ".env.prod-local"], project)
    stacks = {
        "base": ["-f", "docker-compose.yml"],
        "dev": ["-f", "docker-compose.dev.yml"],
        "frontend": ["-f", "docker-compose.frontend.yml"],
        "prod": ["--env-file", ".env.prod-local", "-f", "docker-compose.prod.yml"],
        "prod-local": [
            "--env-file",
            ".env.prod-local",
            "-f",
            "docker-compose.prod.yml",
            "-f",
            "docker-compose.prod-local.yml",
        ],
    }
    resolved = {
        name: yaml.safe_load(_run(["docker", "compose", *args, "config"], project))
        for name, args in stacks.items()
    }
    local = resolved["prod-local"]["services"]
    assert "traefik" not in local, "the rehearsal publishes ports instead of running Traefik"
    # Keelstone hardening: secrets readable by their owner only, the rehearsal on the loopback
    # interface, the Valkey password off every command line, forwarded headers from the proxy.
    assert (project / ".env.prod-local").stat().st_mode & 0o077 == 0
    for name in ("app", "frontend"):
        assert local[name]["ports"], name
    # Every stack of the developer's machine, as Compose resolves it, publishes on the loopback
    # interface only (issue 16): an address Compose did not read would mean every interface.
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    loopback = questions["local_bind_address"]["default"]
    for stack in ("base", "dev", "frontend", "prod-local"):
        ports = [
            (name, port)
            for name, service in resolved[stack]["services"].items()
            for port in service.get("ports", [])
        ]
        assert ports, stack
        assert {port.get("host_ip") for _, port in ports} == {loopback}, (stack, ports)
    proxy_subnet = questions["proxy_network_subnet"]["default"]
    password = dict(
        line.split("=", 1)
        for line in (project / ".env.prod-local").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    )["REDIS_PASSWORD"]
    for name in ("prod", "prod-local"):
        redis = resolved[name]["services"]["redis"]
        assert password not in json.dumps([redis["command"], redis["healthcheck"]]), name
        app = resolved[name]["services"]["app"]
        assert app["environment"]["FORWARDED_ALLOW_IPS"] == proxy_subnet, name
        # The bootstrap checks the Garage secrets the garage service runs with, and the API
        # waits for it: weak or published values stop the stack.
        services = resolved[name]["services"]
        garage, bootstrap = (
            services["garage"]["environment"],
            services["garage-init"]["environment"],
        )
        for secret in ("GARAGE_RPC_SECRET", "GARAGE_ADMIN_TOKEN"):
            assert bootstrap[secret] == garage[secret], (name, secret)
        assert bootstrap["ENVIRONMENT"] == "production", name
        waits_for = app["depends_on"]["garage-init"]["condition"]
        assert waits_for == "service_completed_successfully", name
        assert "--forwarded-allow-ips" not in " ".join(app["command"]), name
        # Least privilege, as Compose resolves it (issue 18): the bootstrap receives its own
        # values only, and the Qdrant key reaches Qdrant as a secret, not in its environment.
        assert set(bootstrap) == {
            "GARAGE_RPC_SECRET",
            "GARAGE_ADMIN_TOKEN",
            "ENVIRONMENT",
            "S3_BUCKET",
            "S3_ACCESS_KEY",
            "S3_SECRET_KEY",
            "STORAGE_BACKEND",
            "S3_ENDPOINT",
            "S3_REGION",
            "S3_ADDRESSING_STYLE",
            "GARAGE_ADMIN_URL",
        }, name
        qdrant = services["qdrant"]
        assert not qdrant.get("environment"), name
        assert qdrant["image"].endswith("-unprivileged"), name
        assert [entry["source"] for entry in qdrant["secrets"]] == ["qdrant_api_key"], name
        assert resolved[name]["secrets"]["qdrant_api_key"]["environment"] == "QDRANT_API_KEY"
        # One bucket: the bootstrap prepares the bucket the API and the workers use.
        buckets = {
            service: values["environment"]["S3_BUCKET"]
            for service, values in services.items()
            if "S3_BUCKET" in (values.get("environment") or {})
        }
        assert {"app", "garage-init"} < set(buckets) and len(set(buckets.values())) == 1, buckets
    # One required variable missing at a time: Compose reports only the first one it meets, and
    # which one comes first depends on its version.
    for variable, message in (
        ("ACME_EMAIL", "ACME_EMAIL is required"),
        # Qdrant runs with a key, which the API and the workers send: none starts without it.
        ("QDRANT_API_KEY", "QDRANT_API_KEY is required"),
    ):
        incomplete = project / ".env.incomplete"
        incomplete.write_text(
            "".join(
                line + "\n"
                for line in (project / ".env.prod-local").read_text(encoding="utf-8").splitlines()
                if not line.startswith(f"{variable}=")
            ),
            encoding="utf-8",
        )
        command = ["docker", "compose", "--env-file", str(incomplete)]
        command += ["-f", "docker-compose.prod.yml", "config"]
        refused = subprocess.run(
            command,
            cwd=project,
            capture_output=True,
            text=True,
            check=False,
        )
        assert refused.returncode != 0 and message in refused.stderr, (variable, refused.stderr)
    assert local["app"]["environment"]["ENVIRONMENT"] == "production"
    assert local["frontend"]["build"]["args"]["VITE_API_URL"] == "http://localhost:8000"
    images = {svc.get("image") for svc in resolved["prod"]["services"].values()}
    assert "acme_service_backend:dev" not in images, "production must not run the dev image"
    for path in project.glob("docker-compose*.yml"):
        assert "NEXT_PUBLIC" not in path.read_text(encoding="utf-8"), path.name
    # Documents go to the Garage service: pinned image, bootstrap before the API, S3 settings
    # and secrets from the environment, never from the committed configuration.
    for name in ("dev", "prod", "prod-local"):
        services = resolved[name]["services"]
        assert re.fullmatch(r"dxflrs/garage:v\d+\.\d+\.\d+", services["garage"]["image"]), name
        assert services["app"]["depends_on"]["garage-init"]["condition"] == (
            "service_completed_successfully"
        )
        assert services["app"]["environment"]["S3_ENDPOINT"] == "http://garage:3900", name
        assert services["app"]["environment"]["STORAGE_BACKEND"] == "s3", name
    local_secrets = local["garage"]["environment"]
    assert len(local_secrets["GARAGE_RPC_SECRET"]) == 64, "generated for the rehearsal"
    assert re.fullmatch(r"GK[0-9a-f]{24}", local["app"]["environment"]["S3_ACCESS_KEY"])
    secret = local["app"]["environment"]["S3_SECRET_KEY"]
    assert local["garage-init"]["environment"]["S3_SECRET_KEY"] == secret
    garage_toml = (project / "garage" / "garage.toml").read_text(encoding="utf-8")
    assert "rpc_secret =" not in garage_toml and "admin_token =" not in garage_toml
