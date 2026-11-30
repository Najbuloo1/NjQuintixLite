"""
push_to_github.py — Upload all tracked project files to GitHub via REST API.

Usage:
    python push_to_github.py <GITHUB_PAT>

The script:
  1. Collects all files NOT excluded by .gitignore rules (mirrors the tracked set).
  2. For each file, creates or updates the blob on branch 'main' via the
     GitHub Contents API (PUT /repos/{owner}/{repo}/contents/{path}).
  3. Prints a summary of uploaded / skipped files.

No git installation required — uses only Python stdlib (urllib.request).
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# ── Configuration ────────────────────────────────────────────────────────────
OWNER = "Najbuloo1"
REPO  = "NjQuintixLite"
BRANCH = "main"
ROOT  = Path(__file__).parent.resolve()
COMMIT_MSG = (
    "Add 3-model LONG-only breakout-retest paper trading system "
    "(combo2, runner, ctrl_02) with Telegram alerts, "
    "authenticated dashboard, and backtesting engine"
)

# Directories / patterns to SKIP (mirrors .gitignore)
SKIP_DIRS = {".git", "__pycache__", "state", "logs", "data", ".pytest_cache"}
SKIP_FILES = {".env"}
SKIP_EXT   = {".pyc", ".pyo"}
# ─────────────────────────────────────────────────────────────────────────────


def api_request(url: str, pat: str, method: str = "GET", payload: dict | None = None):
    headers = {
        "Authorization": f"token {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "NjQuintixLite-push-script/1.0",
    }
    data = json.dumps(payload).encode() if payload else None
    req  = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode()), resp.status
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        return json.loads(body) if body.startswith("{") else {"message": body}, e.code


def get_existing_sha(path: str, pat: str) -> str | None:
    url = f"https://api.github.com/repos/{OWNER}/{REPO}/contents/{path}?ref={BRANCH}"
    resp, status = api_request(url, pat)
    if status == 200 and isinstance(resp, dict):
        return resp.get("sha")
    return None


def collect_files() -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fname in filenames:
            if fname in SKIP_FILES:
                continue
            if any(fname.endswith(ext) for ext in SKIP_EXT):
                continue
            files.append(Path(dirpath) / fname)
    return sorted(files)


def push_file(file_path: Path, pat: str) -> str:
    rel = file_path.relative_to(ROOT).as_posix()
    try:
        content = file_path.read_bytes()
    except Exception as e:
        return f"  SKIP  {rel}  ({e})"

    b64 = base64.b64encode(content).decode()
    sha = get_existing_sha(rel, pat)

    payload: dict = {
        "message": COMMIT_MSG,
        "content": b64,
        "branch": BRANCH,
    }
    if sha:
        payload["sha"] = sha

    url = f"https://api.github.com/repos/{OWNER}/{REPO}/contents/{rel}"
    resp, status = api_request(url, pat, method="PUT", payload=payload)

    if status in (200, 201):
        action = "updated" if sha else "created"
        return f"  OK    {rel}  ({action})"
    else:
        msg = resp.get("message", str(resp))
        return f"  FAIL  {rel}  [{status}] {msg}"


def ensure_repo_exists(pat: str):
    url = f"https://api.github.com/repos/{OWNER}/{REPO}"
    _, status = api_request(url, pat)
    if status == 200:
        print(f"[repo] {OWNER}/{REPO} already exists — pushing to it.")
        return
    # Try to create (private repo)
    payload = {
        "name": REPO,
        "description": "3-model LONG-only breakout-retest paper trading system",
        "private": True,
        "auto_init": False,
    }
    _, status = api_request("https://api.github.com/user/repos", pat, "POST", payload)
    if status in (200, 201):
        print(f"[repo] Created private repo {OWNER}/{REPO}.")
        time.sleep(2)  # let GitHub settle
    else:
        print(f"[repo] Warning: could not create repo (status={status}). "
              "Make sure it exists on GitHub first.")


def main():
    if len(sys.argv) < 2:
        print("Usage: python push_to_github.py <GITHUB_PAT>")
        sys.exit(1)

    pat   = sys.argv[1].strip()
    files = collect_files()

    print(f"\nNjQuintixLite → github.com/{OWNER}/{REPO}  (branch: {BRANCH})")
    print(f"Files to upload: {len(files)}\n")

    ensure_repo_exists(pat)

    results = []
    for i, f in enumerate(files, 1):
        result = push_file(f, pat)
        print(f"[{i:03d}/{len(files):03d}] {result}")
        results.append(result)
        time.sleep(0.3)  # GitHub rate-limit buffer

    ok   = sum(1 for r in results if "OK" in r)
    fail = sum(1 for r in results if "FAIL" in r)
    skip = sum(1 for r in results if "SKIP" in r)
    print(f"\n── Summary ──")
    print(f"  Uploaded : {ok}")
    print(f"  Failed   : {fail}")
    print(f"  Skipped  : {skip}")
    if fail == 0:
        print(f"\n✅  All files pushed to https://github.com/{OWNER}/{REPO}")
    else:
        print(f"\n⚠️   {fail} file(s) failed — see FAIL lines above.")
        sys.exit(1)


if __name__ == "__main__":
    main()
