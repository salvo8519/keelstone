"""Import the two upstream templates into ``template/``.

Sources (both MIT, see THIRD_PARTY_NOTICES.md and PROVENANCE.md):

* vstorm-co/full-stack-ai-agent-template: the backend, deployment and agent
  layers. Its cookiecutter files are kept as they are, with two mechanical
  changes so that Copier can render them:
  - the ``cookiecutter.`` prefix is dropped from every Jinja expression;
  - files that contain Jinja get the ``.jinja`` suffix (Copier renders only those).
  The branches that Keelstone's fixed options never render are pruned (``prune.py``), and the
  files that every project removes because of those options are not imported
  (``VSTORM_PRUNED_PATHS``), so a re-sync does not bring them back.
  Its Next.js frontend is not imported.
* fastapi/full-stack-fastapi-template: the React frontend, copied verbatim.

The upstream post-generation hook becomes ``template/_post_gen.py.jinja`` and
runs as a Copier task.

Keelstone changes on top of the import live in the same files, so the script
never writes into a non-empty directory. For a re-sync, import into an empty
scratch directory and merge it into ``template/`` with a three-way diff against
the previous import (see PROVENANCE.md, Re-sync procedure).
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The pruner sits next to this script; scripts/ is the root of the tooling's imports.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from upstream.prune import JINJA_MARKERS, PruneError, fixed_values, prune_text

VSTORM_PROJECT_DIR = Path("template") / "{{cookiecutter.project_slug}}"
VSTORM_HOOK = Path("template") / "hooks" / "post_gen_project.py"
OFFICIAL_FRONTEND = Path("frontend")

# Upstream paths (relative to the generated project root) not imported.
VSTORM_EXCLUDED_TOP_LEVEL = {
    "frontend",  # replaced by the official React frontend
}

# Upstream top-level directories moved by Keelstone (relative to the generated project root).
VSTORM_RELOCATED_TOP_LEVEL = {
    # The email loader resolves emails/ next to app/, and only backend/ is in the image.
    "emails": Path("backend") / "emails",
}

# Upstream files (relative to the generated project root, without ``.jinja``) that no Keelstone
# project contains, because the options they serve are fixed off: removed by the hook or rendered
# empty, or never read. Grouped by the areas of prune.PRUNED_VARIABLES.
VSTORM_PRUNED_PATHS: dict[str, tuple[str, ...]] = {
    # Credit billing: the upstream hook removes these whenever billing or credits are off.
    "billing": (
        ".claude/skills/billing-stripe",
        "backend/app/api/routes/v1/billing.py",
        # Deletes nothing without credits: it asked for confirmation and deleted no row.
        "backend/app/commands/cleanup.py",
        "backend/app/commands/sync_stripe_plans.py",
        "backend/app/db/models/credit_transaction.py",
        "backend/app/db/models/plan.py",
        "backend/app/db/models/stripe_event.py",
        "backend/app/db/models/subscription.py",
        "backend/app/repositories/credit_transaction.py",
        "backend/app/repositories/plan.py",
        "backend/app/repositories/stripe_event.py",
        "backend/app/repositories/subscription.py",
        "backend/app/repositories/usage_event.py",
        "backend/app/schemas/billing.py",
        "backend/app/services/anomaly_detection.py",
        "backend/app/services/billing",
        "backend/app/services/usage.py",
        "backend/app/worker/tasks/anomaly_tasks.py",
        "backend/app/worker/tasks/cleanup_tasks.py",
        "backend/app/worker/tasks/email_tasks.py",
        "backend/tests/test_stripe_seats.py",
        # Emails that only the billing services send (after the move of emails/ to backend/).
        *(
            f"backend/emails/compiled/{name}.{kind}"
            for name in (
                "low_credits",
                "payment_failed",
                "payment_succeeded",
                "subscription_canceled",
                "subscription_changed",
                "trial_ending",
                "trial_expired",
            )
            for kind in ("html", "txt")
        ),
    ),
}

# House style: no emoji or pictographic icons in any file (same rule and range as
# scripts/check_style.py). Known symbols get a plain-text equivalent; any other
# pictograph is dropped.
HOUSE_STYLE_REPLACEMENTS = {
    "\u2705": "OK",  # white heavy check mark
    "\u274c": "ERROR",  # cross mark
    "\u25b6": "->",  # play button
    "\u26a0\ufe0f": "WARNING:",
    "\u26a0": "WARNING:",
    "\u2713": "OK",  # check mark
    "\u2717": "FAILED",  # ballot x
    "\U0001f527": "Tool:",  # wrench
    "\U0001f44d": "thumbs up",
    "\U0001f44e": "thumbs down",
}
_PICTOGRAPH = "[\U0001f000-\U0001faff\u2600-\u27bf\u25a0-\u25ff\u2b00-\u2bff\ufe0f]+"
PICTOGRAPH_AT_END = re.compile(r"[ \t]*" + _PICTOGRAPH + r"[ \t]*(?=[\"'<\n]|$)", re.MULTILINE)
PICTOGRAPH_INLINE = re.compile(_PICTOGRAPH + r"[ \t]*")
POST_GEN_NAME = "_post_gen.py.jinja"


def _is_text(path: Path) -> bool:
    try:
        path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _house_style(text: str) -> str:
    for symbol, plain in HOUSE_STYLE_REPLACEMENTS.items():
        text = text.replace(symbol, plain)
    # A pictograph at the end of a phrase takes the space before it; elsewhere the space after it.
    text = PICTOGRAPH_AT_END.sub("", text)
    return PICTOGRAPH_INLINE.sub("", text)


def _convert_text(text: str) -> str:
    return text.replace("cookiecutter.", "")


def _pruned(text: str, fixed: Mapping[str, Any], source: Path) -> str:
    try:
        return prune_text(text, fixed)
    except PruneError as error:
        raise PruneError(source, str(error)) from None


def _pruned_path(rel: Path) -> bool:
    return any(
        rel == Path(pruned) or Path(pruned) in rel.parents
        for paths in VSTORM_PRUNED_PATHS.values()
        for pruned in paths
    )


def import_vstorm(vstorm_root: Path, dest: Path, fixed: Mapping[str, Any]) -> int:
    src_root = vstorm_root / VSTORM_PROJECT_DIR
    if not src_root.is_dir():
        raise FileNotFoundError(src_root)
    count = 0
    for src in sorted(src_root.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(src_root)
        if rel.parts[0] in VSTORM_EXCLUDED_TOP_LEVEL:
            continue
        if rel.parts[0] in VSTORM_RELOCATED_TOP_LEVEL:
            rel = VSTORM_RELOCATED_TOP_LEVEL[rel.parts[0]].joinpath(*rel.parts[1:])
        rel = Path(_convert_text(str(rel)))
        if _pruned_path(rel):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if _is_text(src):
            text = src.read_text(encoding="utf-8")
            converted = _pruned(_house_style(_convert_text(text)), fixed, src)
            if any(marker in converted for marker in JINJA_MARKERS):
                target = target.with_name(target.name + ".jinja")
            target.write_text(converted, encoding="utf-8")
        else:
            shutil.copyfile(src, target)
        shutil.copymode(src, target)
        count += 1
    hook = vstorm_root / VSTORM_HOOK
    hook_text = _pruned(_house_style(_convert_text(hook.read_text(encoding="utf-8"))), fixed, hook)
    (dest / POST_GEN_NAME).write_text(hook_text, encoding="utf-8")
    return count


def import_official_frontend(official_root: Path, dest: Path) -> int:
    src_root = official_root / OFFICIAL_FRONTEND
    target_root = dest / "frontend"
    count = 0
    for src in sorted(src_root.rglob("*")):
        if not src.is_file() or "node_modules" in src.parts:
            continue
        target = target_root / src.relative_to(src_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        if _is_text(src):
            target.write_text(_house_style(src.read_text(encoding="utf-8")), encoding="utf-8")
            shutil.copymode(src, target)
        else:
            shutil.copy2(src, target)
        count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--vstorm", type=Path, required=True, help="clone of vstorm-co/full-stack-ai-agent-template"
    )
    parser.add_argument(
        "--official", type=Path, required=True, help="clone of fastapi/full-stack-fastapi-template"
    )
    parser.add_argument("--dest", type=Path, required=True, help="empty directory to import into")
    parser.add_argument(
        "--context",
        type=Path,
        default=Path("copier/vstorm.yml"),
        help="values of the fixed options whose branches are pruned",
    )
    args = parser.parse_args(argv)

    if args.dest.exists() and any(args.dest.iterdir()):
        print(f"{args.dest} is not empty; import into an empty directory", file=sys.stderr)
        return 1
    args.dest.mkdir(parents=True, exist_ok=True)

    n_backend = import_vstorm(args.vstorm, args.dest, fixed_values(args.context))
    n_frontend = import_official_frontend(args.official, args.dest)
    print(f"imported {n_backend} files from vstorm, {n_frontend} from the official frontend")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
