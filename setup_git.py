#!/usr/bin/env python3
"""
setup_git.py — Local Git bootstrap for TIGER Core.

Safely initializes a repository (without overwriting an existing .git config),
ensures a credential-safe .gitignore, creates an initial commit when needed,
and prints clear steps for linking a GitHub remote and pushing.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
GITIGNORE_PATH = ROOT / ".gitignore"

REQUIRED_IGNORE_LINES = [
    "# --- TIGER / credential safety (managed by setup_git.py) ---",
    "logs/",
    "logs/**",
    ".env",
    ".env.*",
    "!.env.example",
    "*.pem",
    "*.key",
    "__pycache__/",
    "*.py[cod]",
    ".venv/",
    "venv/",
    "*.log",
]


class SetupGitError(RuntimeError):
    """Raised for expected, user-facing setup failures."""


def run_git(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a git command in the project root and return the completed process."""
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(ROOT),
            check=check,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise SetupGitError(
            "Git was not found on this system. Install Git from https://git-scm.com/ "
            "and reopen your terminal, then run: python setup_git.py"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise SetupGitError(f"Git command failed ({' '.join(args)}): {detail}") from exc


def ensure_git_installed() -> str:
    """Check that the git binary is available; return version string."""
    if shutil.which("git") is None:
        raise SetupGitError(
            "Git is not installed (or not on PATH).\n"
            "  1) Install Git: https://git-scm.com/downloads\n"
            "  2) Restart the terminal\n"
            "  3) Re-run: python setup_git.py"
        )
    result = run_git(["--version"])
    version = (result.stdout or "").strip() or "git"
    print(f"[1/5] Git detected: {version}")
    return version


def ensure_repository() -> bool:
    """
    Initialize a local repo if missing.

    Returns True if this run created the repo, False if one already existed.
    Never deletes or rewrites an existing .git directory.
    """
    git_dir = ROOT / ".git"
    if git_dir.exists():
        # Confirm it is a usable repo without touching config.
        probe = run_git(["rev-parse", "--is-inside-work-tree"], check=False)
        if probe.returncode == 0 and (probe.stdout or "").strip() == "true":
            print("[2/5] Existing Git repository detected — leaving .git configuration untouched.")
            return False
        raise SetupGitError(
            "A .git path exists but does not look like a valid repository. "
            "Refusing to overwrite it. Fix or remove .git manually, then retry."
        )

    run_git(["init"])
    print("[2/5] Initialized a new local Git repository (git init).")
    return True


def ensure_gitignore() -> None:
    """Check for or create .gitignore; append required safety rules if missing."""
    existing = ""
    if GITIGNORE_PATH.is_file():
        existing = GITIGNORE_PATH.read_text(encoding="utf-8", errors="replace")
        print("[3/5] Found existing .gitignore — ensuring required exclusions are present.")
    else:
        print("[3/5] Creating default .gitignore for logs/ and environment secrets.")

    lines = existing.splitlines()
    normalized = {line.strip() for line in lines if line.strip() and not line.strip().startswith("#")}
    additions: list[str] = []
    for rule in REQUIRED_IGNORE_LINES:
        if rule.startswith("#"):
            # Keep a single marker comment if we need to append a block.
            continue
        if rule not in normalized:
            additions.append(rule)

    if not GITIGNORE_PATH.is_file():
        content = "\n".join(REQUIRED_IGNORE_LINES) + "\n"
        GITIGNORE_PATH.write_text(content, encoding="utf-8")
        print("      Wrote new .gitignore with logs/ and .env exclusions.")
        return

    if additions:
        block = ["", REQUIRED_IGNORE_LINES[0], *additions, ""]
        with GITIGNORE_PATH.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(block))
        print(f"      Appended {len(additions)} missing ignore rule(s).")
    else:
        print("      Required exclusions already present.")


def create_initial_commit_if_needed() -> None:
    """
    Stage project files and create the TIGER Core initial commit when appropriate.

    Skips creating a duplicate commit if HEAD already exists and the tree is clean
    after staging ignored paths. Still stages and commits outstanding (non-ignored)
    changes with the required message when the working tree is dirty.
    """
    run_git(["add", "."])

    # Detect whether there is anything staged / to commit.
    staged = run_git(["diff", "--cached", "--name-only"], check=False)
    staged_files = [line for line in (staged.stdout or "").splitlines() if line.strip()]

    head = run_git(["rev-parse", "--verify", "HEAD"], check=False)
    has_head = head.returncode == 0

    if not staged_files and has_head:
        print("[4/5] Working tree already committed — no new commit created.")
        return

    if not staged_files and not has_head:
        # Empty repo with nothing to add (everything ignored) — still try commit will fail.
        print("[4/5] Nothing to commit after git add . (check .gitignore).")
        return

    commit = run_git(
        ["commit", "-m", "Initial commit of TIGER Core via Cursor"],
        check=False,
    )
    if commit.returncode != 0:
        err = ((commit.stderr or "") + (commit.stdout or "")).strip()
        if "Author identity unknown" in err or "user.email" in err:
            raise SetupGitError(
                "Git needs your name/email before committing.\n"
                "  Run these once (replace with your details):\n"
                '    git config --global user.name "Your Name"\n'
                '    git config --global user.email "you@example.com"\n'
                "  Then re-run: python setup_git.py\n"
                f"Details: {err}"
            )
        if "nothing to commit" in err.lower():
            print("[4/5] Nothing new to commit.")
            return
        raise SetupGitError(f"Commit failed: {err}")

    print('[4/5] Created commit: "Initial commit of TIGER Core via Cursor"')


def print_remote_push_instructions() -> None:
    """Explain how to attach a GitHub URL and push."""
    print(
        """
[5/5] Link this Cursor workspace to your online GitHub repository
---------------------------------------------------------------------
1) On GitHub, create a new empty repository (do not add a README if prompted).
2) Copy the repository HTTPS or SSH URL, for example:
     https://github.com/YOUR_USER/YOUR_REPO.git
3) Paste it into the commands below in this project folder:

   # Link your Cursor workspace to the online bucket
   git remote add origin PASTE_YOUR_COPIED_GITHUB_URL_HERE

   # Push the code live
   git push -u origin main

Notes:
- If your default branch is named master instead of main, use:
    git branch -M main
  before the push, OR push with: git push -u origin master
- If origin already exists, skip remote add and run:
    git remote set-url origin PASTE_YOUR_COPIED_GITHUB_URL_HERE
    git push -u origin main
- Never commit real .env secrets; they are ignored by .gitignore.
""".rstrip()
    )


def main() -> int:
    print("TIGER Core — local Git setup")
    print(f"Workspace: {ROOT}")
    try:
        ensure_git_installed()
        ensure_repository()
        ensure_gitignore()
        create_initial_commit_if_needed()
        print_remote_push_instructions()
    except SetupGitError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"\nERROR: File system problem during setup: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"\nERROR: Unexpected failure: {exc}", file=sys.stderr)
        return 1

    print("\nLocal Git setup finished successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
