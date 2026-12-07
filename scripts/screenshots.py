"""Screenshots and the animated tour of a generated project, shown by the READMEs.

The script seeds fictional demo data through the API of a running project, signs in with a
browser, captures the main screens in every language of the README and writes them, optimised:
to ``assets/screenshots/`` for the READMEs (one PNG per screen and language, a dark variant of
one screen, the Italian GIF tour), to ``docs/<lang>/images/screenshots.png`` for the home page of
each edition of the documentation (a grid of the six), and to the showcase of the repository
(``docs/assets/showcase.png`` and ``showcase.gif``, the English screen of the API keys and the
English tour, in the format of the "Showcase image" rule of AGENTS.md). The showcase is always
overwritten at its fixed path, never written under another name: other sites link to it. Run the
script again after a change to the interface.

Bring the project up first (development stack, administrator of ``make seed``, production build
of the frontend, so that no development overlay is captured):

    uvx copier copy --trust --defaults --vcs-ref HEAD . .generated/screenshots
    cd .generated/screenshots
    RATE_LIMITS_DISABLED=true make quickstart
    cd frontend && bun install --frozen-lockfile && bun run build
    bunx vite preview --host 127.0.0.1 --port 3000 --strictPort

Then, from the root of the repository, with Chrome and ffmpeg installed (the recording of the
tour also needs the ffmpeg build of Playwright: ``uv run playwright install ffmpeg``):

    uv run just screenshots --project .generated/screenshots

With the backend run outside Docker, give the Python of the backend:
``--backend-python "uv run --directory backend python"``. ``--no-seed`` reuses the data of an
earlier run; ``--only png`` or ``--only gif`` limits the output. The API reference loads its
bundle from a CDN; without access to it, serve a copy and set ``API_DOCS_SCALAR_JS_URL``.

The script works on a developer's own stack only: ``--api`` and ``--web`` must be on this
machine, the backend refuses to add the members outside a local or development environment, and
it signs in as the development administrator of ``copier.yml`` (``--admin-email`` and
``--admin-password`` for another one). The seed runs once, when the demo organization does not
exist yet; if it stops halfway, the script says how to start again.

The demo data is fictional: the organization Northwind Labs, its members on the reserved
``northwind.example`` domain, a pending invitation and three API keys (one in rotation). Their
passwords are random and never printed. Without a model key the agent does not answer, so no
conversation is staged: the agent layer is shown by the scopes of the keys and the API reference.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from PIL import Image
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
# The READMEs read these files; they stay out of the documentation build.
OUT_DIR = ROOT / "assets" / "screenshots"
# The grid of the home page of an edition of the documentation, under docs/<lang>/.
DOCS_GRID = Path("images") / "screenshots.png"
LANGUAGES = ("en", "it")

VIEWPORT = {"width": 1440, "height": 900}
SCALE = 2
# A PNG above this size is reduced to a palette (screens of an interface lose nothing visible).
PNG_BUDGET = 400 * 1024
GRID_COLUMNS = 3
GRID_TILE = (960, 600)
GRID_GUTTER = 16
GRID_BACKGROUND = (229, 231, 235)
GIF_WIDTH = 1200
GIF_FPS = 10
# The showcase of the repository: path, screen and format of the "Showcase image" rule of
# AGENTS.md. The path is a public contract (other sites link to it): never change or version it.
SHOWCASE_DIR = ROOT / "docs" / "assets"
SHOWCASE_PNG = SHOWCASE_DIR / "showcase.png"
SHOWCASE_GIF = SHOWCASE_DIR / "showcase.gif"
SHOWCASE_SCREEN = "api-keys"
SHOWCASE_SIZE = (1920, 1200)
SHOWCASE_PNG_BUDGET = 1_000_000
SHOWCASE_GIF_BUDGET = 5_000_000
SHOWCASE_GIF_SECONDS = (8.0, 15.0)
# Seconds by which the frames of a Playwright recording trail the page (measured on the tour).
VIDEO_LAG = 0.8

# The development administrator of `make seed`: its single source is copier.yml.
COPIER_YML = ROOT / "copier.yml"
# The stack must be a developer's own: the script signs in with published credentials and the
# backend snippet below opens an owner session.
LOOPBACK_NAMES = {"localhost"}
ADMIN_NAME = "Dana Whitfield"

ORGANIZATION = "Northwind Labs"
DOMAIN = "northwind.example"
MEMBERS = (
    ("Priya Raman", "priya.raman", "admin"),
    ("Tomas Lindqvist", "tomas.lindqvist", "member"),
    ("Grace Okafor", "grace.okafor", "member"),
    ("Hugo Brandt", "hugo.brandt", "viewer"),
)
INVITEE = ("jordan.lee", "member")
# Name, scopes, days until expiry (None: no expiry).
API_KEYS: tuple[tuple[str, list[str], int | None], ...] = (
    ("Support assistant", ["agent:run", "conversations:write", "knowledge:read"], 90),
    ("Document ingestion", ["knowledge:write", "knowledge:read"], 180),
    ("Reporting export", ["conversations:read"], None),
)
# The key rotated with a grace period, so the list shows a key in rotation.
ROTATED_KEY = "Reporting export"
ROTATION_GRACE_MINUTES = 7 * 24 * 60
# How to start the demo data again: the seed runs only when the organization does not exist.
RESET = (
    f"To seed again, delete the organization {ORGANIZATION} (Organizations screen, or "
    f"DELETE /api/v1/orgs/<id>) and the users @{DOMAIN} (Admin screen), or start from an empty "
    "development database (make docker-clean, then make quickstart)."
)

# The screens of the README, in its order: file name and what opens them.
SCREENS = ("sign-in", "organizations", "api-keys", "new-api-key", "admin-users", "api-reference")
DARK_SCREEN = "api-keys"
# Screens without a translation (Scalar and the API contract are in English): one file, no
# language in its name, captured in the first language and used by every README and grid.
UNTRANSLATED = {"api-reference"}


def shot_path(out: Path, screen: str, language: str) -> Path:
    return out / (f"{screen}.png" if screen in UNTRANSLATED else f"{screen}-{language}.png")


# Joins the demo members to the organization, run by the Python of the backend: a membership
# is otherwise created only by accepting an invitation from its e-mail.
JOIN_MEMBERS = """
import asyncio, sys
from uuid import UUID
from app.core.config import settings

if settings.ENVIRONMENT not in ("local", "development"):
    sys.exit(f"Refused: demo members are for a development stack, not {settings.ENVIRONMENT}.")

from app.db.session import system_session
from app.repositories import member as member_repo, user as user_repo

async def main(org_id, pairs):
    async with system_session("screenshots: demo members") as db:
        for pair in pairs:
            email, role = pair.split("=")
            user = await user_repo.get_by_email(db, email)
            if await member_repo.get(db, organization_id=org_id, user_id=user.id) is None:
                await member_repo.create(db, organization_id=org_id, user_id=user.id, role=role)

asyncio.run(main(UUID(sys.argv[1]), sys.argv[2:]))
"""


@dataclass(frozen=True)
class Stack:
    api: str
    web: str
    project: Path
    backend_python: list[str]
    admin_email: str
    admin_password: str


def development_admin() -> tuple[str, str]:
    """The e-mail and password of the development administrator, from copier.yml."""
    # The first document holds the questions; the next one includes the upstream variables.
    questions = next(yaml.safe_load_all(COPIER_YML.read_text(encoding="utf-8")))
    return (
        str(questions["development_admin_email"]["default"]),
        str(questions["development_admin_password"]["default"]),
    )


def require_loopback(url: str) -> str:
    """``url`` without its trailing slash, when it points at this machine; exit otherwise."""
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        local = host in LOOPBACK_NAMES or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if not local:
        sys.exit(f"Refused: {url} is not on this machine (localhost or a loopback address).")
    return url.rstrip("/")


class Api:
    """A minimal JSON client of the API, signed in as the administrator."""

    def __init__(self, stack: Stack) -> None:
        self.base = stack.api + "/api/v1"
        form = urllib.parse.urlencode(
            {"username": stack.admin_email, "password": stack.admin_password}
        )
        token = self._send("POST", "/auth/login", form.encode(), self._form_headers())
        self.headers = {"Authorization": f"Bearer {token['access_token']}"}

    @staticmethod
    def _form_headers() -> dict[str, str]:
        return {"Content-Type": "application/x-www-form-urlencoded"}

    def _send(self, method: str, path: str, data: bytes | None, headers: dict[str, str]) -> Any:
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")
            sys.exit(f"{method} {path}: {error.code} {detail}")
        return json.loads(body) if body else None

    def call(
        self, method: str, path: str, body: object = None, organization: str | None = None
    ) -> Any:
        headers = {**self.headers, "Content-Type": "application/json"}
        if organization:
            headers["X-Organization-Id"] = organization
        data = None if body is None else json.dumps(body).encode()
        return self._send(method, path, data, headers)


def seed(stack: Stack) -> str:
    """Create the demo data once; return the id of the demo organization."""
    api = Api(stack)
    api.call("PATCH", "/users/me", {"full_name": ADMIN_NAME})
    existing = [o for o in api.call("GET", "/orgs")["items"] if o["name"] == ORGANIZATION]
    if existing:
        print(f"{ORGANIZATION} exists: seed skipped. If an earlier seed stopped halfway: {RESET}")
        return str(existing[0]["id"])

    org_id = str(api.call("POST", "/orgs", {"name": ORGANIZATION})["id"])
    try:
        _populate(stack, api, org_id)
    except (Exception, SystemExit):
        print(f"The seed stopped halfway. {RESET}", file=sys.stderr)
        raise
    print(f"Seeded {ORGANIZATION}: {len(MEMBERS)} members, 1 invitation, {len(API_KEYS)} keys")
    return org_id


def _populate(stack: Stack, api: Api, org_id: str) -> None:
    """Members, the invitation and the keys of the new demo organization."""
    pairs = []
    for name, local, role in MEMBERS:
        email = f"{local}@{DOMAIN}"
        # Random, never printed: nobody signs in as these accounts.
        password = secrets.token_urlsafe(18)
        api.call("POST", "/users", {"email": email, "full_name": name, "password": password})
        pairs.append(f"{email}={role}")
    subprocess.run(
        [*stack.backend_python, "-c", JOIN_MEMBERS, org_id, *pairs], cwd=stack.project, check=True
    )
    local, role = INVITEE
    api.call("POST", f"/orgs/{org_id}/invitations", {"email": f"{local}@{DOMAIN}", "role": role})

    now = datetime.now(UTC)
    for name, scopes, days in API_KEYS:
        expires = (now + timedelta(days=days)).isoformat() if days else None
        key = api.call(
            "POST",
            "/api-keys",
            {"name": name, "scopes": scopes, "expires_at": expires},
            organization=org_id,
        )
        # One use, so the list shows when a key was last used.
        request = urllib.request.Request(
            api.base + "/api-keys/introspect", headers={"X-API-Key": key["token"]}
        )
        with urllib.request.urlopen(request, timeout=30):
            pass
        if name == ROTATED_KEY:
            api.call(
                "POST",
                f"/api-keys/{key['id']}/rotate",
                {"grace_minutes": ROTATION_GRACE_MINUTES},
                organization=org_id,
            )


def catalog(project: Path, language: str) -> Callable[[str], str]:
    """The translation of an interface text, read from the catalog of the frontend."""
    path = project / "frontend" / "src" / "locales" / f"{language}.json"
    texts: dict[str, str] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return lambda text: texts.get(text) or text


def new_context(
    browser: Browser,
    language: str,
    theme: str,
    org_id: str | None,
    video_dir: Path | None = None,
) -> BrowserContext:
    context = browser.new_context(
        viewport=VIEWPORT,  # type: ignore[arg-type]
        device_scale_factor=1 if video_dir else SCALE,
        locale=language,
        color_scheme="dark" if theme == "dark" else "light",
        record_video_dir=str(video_dir) if video_dir else None,
        record_video_size=VIEWPORT if video_dir else None,  # type: ignore[arg-type]
    )
    storage = {"language": language, "vite-ui-theme": theme}
    if org_id:
        storage["active_organization_id"] = org_id
    context.add_init_script(
        f"for (const [k, v] of Object.entries({json.dumps(storage)})) localStorage.setItem(k, v)"
    )
    return context


def settle(page: Page) -> None:
    """Wait until the page has loaded its data and drawn it."""
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(400)


def sign_in(page: Page, stack: Stack, typing_delay: float = 0) -> None:
    page.goto(f"{stack.web}/login")
    settle(page)
    page.get_by_test_id("email-input").press_sequentially(stack.admin_email, delay=typing_delay)
    page.get_by_test_id("password-input").press_sequentially(
        stack.admin_password, delay=typing_delay
    )
    page.locator("button[type=submit]").click()
    page.wait_for_url(f"{stack.web}/")
    settle(page)


def open_screen(page: Page, stack: Stack, screen: str, tr: Callable[[str], str]) -> None:
    """Navigate to ``screen`` as a user would and wait for its data."""
    paths = {
        "organizations": "/organizations",
        "api-keys": "/api-keys",
        "new-api-key": "/api-keys",
        "admin-users": "/admin",
    }
    if screen == "api-reference":
        # The section of the agent layer, by its tag.
        page.goto(f"{stack.api}/docs#tag/agent")
        page.get_by_text("Download OpenAPI Document").first.wait_for()
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(1500)
        return
    page.goto(stack.web + paths[screen])
    settle(page)
    if screen in {"api-keys", "new-api-key"}:
        page.get_by_text(ROTATED_KEY).first.wait_for()
    if screen == "new-api-key":
        page.get_by_role("button", name=tr("New API key")).click()
        dialog = page.get_by_role("dialog")
        dialog.locator("input").first.fill("Partner portal")
        for scope in ("agent:run", "knowledge:read"):
            dialog.get_by_text(scope, exact=True).click()
        page.wait_for_timeout(400)


def optimise(path: Path, budget: int = PNG_BUDGET) -> None:
    """Reduce a PNG to a palette when it exceeds the budget."""
    if path.stat().st_size <= budget:
        return
    image = Image.open(path).convert("RGB")
    image.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(
        path, optimize=True
    )


def showcase_png(shot: Path, target: Path = SHOWCASE_PNG) -> Path:
    """Overwrite the showcase with ``shot``, scaled to the size and budget of the rule."""
    image = Image.open(shot).convert("RGB")
    width, height = SHOWCASE_SIZE
    if image.width * height != image.height * width:
        sys.exit(f"{shot} is {image.width}x{image.height}, not 16:10 like the showcase.")
    target.parent.mkdir(parents=True, exist_ok=True)
    image.resize(SHOWCASE_SIZE, Image.Resampling.LANCZOS).save(target, optimize=True)
    optimise(target, SHOWCASE_PNG_BUDGET)
    if target.stat().st_size >= SHOWCASE_PNG_BUDGET:
        sys.exit(f"{target} is {target.stat().st_size} bytes, over {SHOWCASE_PNG_BUDGET}.")
    return target


def showcase_gif_problems(seconds: float, size: int) -> list[str]:
    """What keeps an animation of ``seconds`` and ``size`` bytes from being the showcase."""
    shortest, longest = SHOWCASE_GIF_SECONDS
    problems = []
    if not shortest <= seconds <= longest:
        problems.append(f"lasts {seconds:.1f} seconds, not {shortest:g} to {longest:g}")
    if size >= SHOWCASE_GIF_BUDGET:
        problems.append(f"is {size} bytes, over {SHOWCASE_GIF_BUDGET}")
    return problems


def check_showcase_gif(path: Path = SHOWCASE_GIF) -> None:
    """Exit when the animation of the showcase breaks the limits of the rule."""
    seconds = float(
        subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            check=True, capture_output=True, text=True,
        ).stdout
    )  # fmt: skip
    problems = showcase_gif_problems(seconds, path.stat().st_size)
    if problems:
        sys.exit(f"{path} " + "; ".join(problems) + ": adjust the waits of the tour.")


def gif(source: Path, target: Path, keep: tuple[tuple[float, float], ...]) -> Path:
    """The parts ``keep`` (start, stop in seconds) of a video, joined into a GIF."""
    parts = "".join(
        f"[0:v]trim=start={start:.2f}:end={stop:.2f},setpts=PTS-STARTPTS[s{index}];"
        for index, (start, stop) in enumerate(keep)
    )
    joined = "".join(f"[s{index}]" for index in range(len(keep)))
    graph = (
        f"{parts}{joined}concat=n={len(keep)}:v=1:a=0,"
        f"fps={GIF_FPS},scale={GIF_WIDTH}:-1:flags=lanczos,split[a][b];"
        "[a]palettegen=max_colors=128:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-y", "-i", str(source),
            "-filter_complex", graph, "-loop", "0", str(target),
        ],
        check=True,
    )  # fmt: skip
    return target


def capture(browser: Browser, stack: Stack, language: str, org_id: str, out: Path) -> list[Path]:
    tr = catalog(stack.project, language)
    shots: list[Path] = []
    context = new_context(browser, language, "light", org_id)
    page = context.new_page()
    page.goto(f"{stack.web}/login")
    settle(page)
    page.get_by_test_id("email-input").fill(stack.admin_email)
    shots.append(out / f"sign-in-{language}.png")
    page.screenshot(path=shots[-1])
    page.get_by_test_id("email-input").fill("")
    sign_in(page, stack)
    for screen in SCREENS[1:]:
        shots.append(shot_path(out, screen, language))
        if screen in UNTRANSLATED and language != LANGUAGES[0] and shots[-1].exists():
            continue
        open_screen(page, stack, screen, tr)
        page.screenshot(path=shots[-1])
        optimise(shots[-1])
    context.close()

    if language == LANGUAGES[0]:
        context = new_context(browser, language, "dark", org_id)
        page = context.new_page()
        sign_in(page, stack)
        open_screen(page, stack, DARK_SCREEN, tr)
        page.screenshot(path=out / f"{DARK_SCREEN}-dark-{language}.png")
        optimise(out / f"{DARK_SCREEN}-dark-{language}.png")
        context.close()

    optimise(shots[0])
    if language == LANGUAGES[0]:
        showcase_png(shot_path(out, SHOWCASE_SCREEN, language))
    grid(shots, ROOT / "docs" / language / DOCS_GRID)
    return shots


def grid(shots: list[Path], target: Path) -> None:
    """The screens side by side, with a thin neutral gutter and nothing else."""
    width, height = GRID_TILE
    rows = -(-len(shots) // GRID_COLUMNS)
    canvas = Image.new(
        "RGB",
        (
            GRID_COLUMNS * width + (GRID_COLUMNS + 1) * GRID_GUTTER,
            rows * height + (rows + 1) * GRID_GUTTER,
        ),
        GRID_BACKGROUND,
    )
    for index, shot in enumerate(shots):
        tile = Image.open(shot).convert("RGB").resize(GRID_TILE, Image.Resampling.LANCZOS)
        column, row = index % GRID_COLUMNS, index // GRID_COLUMNS
        canvas.paste(
            tile,
            (
                GRID_GUTTER + column * (width + GRID_GUTTER),
                GRID_GUTTER + row * (height + GRID_GUTTER),
            ),
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(target, optimize=True)
    optimise(target)


def tour(browser: Browser, stack: Stack, language: str, org_id: str, out: Path) -> Path:
    """Record the tour as a video, then convert it to a GIF with its own palette."""
    tr = catalog(stack.project, language)
    with tempfile.TemporaryDirectory() as tmp:
        context = new_context(browser, language, "light", None, video_dir=Path(tmp))
        page = context.new_page()
        started = time.monotonic()
        # The sign-in and the dashboard are cut: the tour opens on the organizations.
        sign_in(page, stack)
        page.locator('a[href="/organizations"]').first.click()
        settle(page)
        offset = time.monotonic() - started
        page.wait_for_timeout(500)
        row = page.locator("li", has_text=ORGANIZATION)
        row.get_by_role("button").click()
        settle(page)
        page.wait_for_timeout(1800)
        page.locator('a[href="/api-keys"]').first.click()
        settle(page)
        page.wait_for_timeout(1300)
        page.get_by_role("button", name=tr("New API key")).click()
        dialog = page.get_by_role("dialog")
        dialog.locator("input").first.press_sequentially("Partner portal", delay=25)
        for scope in ("agent:run", "knowledge:read"):
            dialog.get_by_text(scope, exact=True).click()
            page.wait_for_timeout(300)
        page.wait_for_timeout(900)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        # The API reference draws itself for a few seconds: that part is cut from the tour.
        cut_from = time.monotonic() - started
        open_screen(page, stack, "api-reference", tr)
        # Its rendering keeps the page busy, so frames trail further here: resume later.
        page.wait_for_timeout(2000)
        cut_to = time.monotonic() - started
        page.wait_for_timeout(2500)
        end = time.monotonic() - started
        # Frames reach the recording later than the page draws them; the tail leaves room.
        page.wait_for_timeout(int(VIDEO_LAG * 1000) + 500)
        video = page.video
        context.close()
        assert video is not None
        keep = tuple(
            (start + VIDEO_LAG, stop + VIDEO_LAG)
            for start, stop in ((offset, cut_from), (cut_to, end))
        )
        # The English tour is the animation of the showcase; the others stay with the READMEs.
        if language == LANGUAGES[0]:
            gif(Path(video.path()), SHOWCASE_GIF, keep)
            check_showcase_gif()
            return SHOWCASE_GIF
        return gif(Path(video.path()), out / f"tour-{language}.gif", keep)


@contextmanager
def chrome(channel: str, executable: str | None, language: str) -> Iterator[Browser]:
    # Pages of the stack are local; the API reference loads its bundle from a CDN, through the
    # proxy of the environment when there is one. The browser runs in the language of the
    # capture, so its own controls (the date field) follow it too.
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel=None if executable else channel,
            executable_path=executable,
            # Chrome on Linux takes the language of its own controls from the environment.
            args=[f"--lang={language}"],
            env={**os.environ, "LANGUAGE": language},
            proxy={"server": proxy, "bypass": "localhost,127.0.0.1"} if proxy else None,
        )
        try:
            yield browser
        finally:
            browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", type=Path, required=True, help="the generated project")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--web", default="http://localhost:3000")
    parser.add_argument(
        "--backend-python",
        default="docker compose -f docker-compose.dev.yml exec -T app python",
        help="the Python of the backend, run from the project directory",
    )
    email, password = development_admin()
    parser.add_argument(
        "--admin-email", default=email, help="the administrator (default: that of make seed)"
    )
    parser.add_argument("--admin-password", default=password)
    parser.add_argument("--channel", default="chrome", help="the browser channel of Playwright")
    parser.add_argument("--executable", help="a browser executable instead of the channel")
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--languages", nargs="+", default=list(LANGUAGES))
    parser.add_argument("--only", choices=["png", "gif"])
    parser.add_argument("--no-seed", action="store_true", help="reuse the data of an earlier run")
    args = parser.parse_args()

    stack = Stack(
        api=require_loopback(args.api),
        web=require_loopback(args.web),
        project=args.project.resolve(),
        backend_python=shlex.split(args.backend_python),
        admin_email=args.admin_email,
        admin_password=args.admin_password,
    )
    if args.no_seed:
        org_id = next(
            str(o["id"])
            for o in Api(stack).call("GET", "/orgs")["items"]
            if o["name"] == ORGANIZATION
        )
    else:
        org_id = seed(stack)
    args.out.mkdir(parents=True, exist_ok=True)
    for language in args.languages:
        with chrome(args.channel, args.executable, language) as browser:
            if args.only != "gif":
                capture(browser, stack, language, org_id, args.out)
            if args.only != "png":
                tour(browser, stack, language, org_id, args.out)
    grids = [ROOT / "docs" / language / DOCS_GRID for language in args.languages]
    showcase = [SHOWCASE_PNG, SHOWCASE_GIF]
    for path in [*sorted(args.out.iterdir()), *(p for p in [*grids, *showcase] if p.exists())]:
        print(f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}"
              f"  {path.stat().st_size // 1024} KB")  # fmt: skip


if __name__ == "__main__":
    main()
