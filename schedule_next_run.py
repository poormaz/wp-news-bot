"""Start the next time slot's bot run (one post every POST_EVERY_HOURS hours, default 2).

GitHub's own schedule is unreliable for this repository: in December 2026 the "every 2 hours"
cron fired only 1 to 3 times a day, and the 15-minute cron did not fire at all for over an hour
after it was added. So each run starts the next one itself: it waits until START_MINUTE past
the start of the next slot (slots begin at UTC hours divisible by POST_EVERY_HOURS, so with
the default 2: 00:03, 02:03, 04:03 ...), then starts this workflow again with hourly=true
(the input's name is kept for runs already waiting). The cron in the workflow is only a
backup that restarts this chain if it ever stops (a cancelled or timed-out run).

If another run of the workflow is already waiting to start (someone clicked "Run workflow",
or a backup trigger fired), this run stops waiting at once and lets that run go first. That
run starts the next one when it finishes, so there is only ever one chain.

To stop the bot: Actions > wp-news-bot > "..." > Disable workflow.

Standard library only. Needs GITHUB_TOKEN with actions: write.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
START_MINUTE = 3
WAITING = {"queued", "pending", "waiting", "requested"}


def every_hours() -> int:
    """Hours between posts (repository variable POST_EVERY_HOURS, default 2, 1 to 5)."""
    try:
        return min(5, max(1, int(os.environ.get("POST_EVERY_HOURS") or 2)))
    except ValueError:
        return 2


def _api(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "wp-news-bot",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def slot_start(now: datetime, every: int) -> datetime:
    """Start of the slot that `now` is in (slots begin at UTC hours divisible by `every`)."""
    return now.replace(hour=now.hour - now.hour % every, minute=0, second=0, microsecond=0)


def next_start(now: datetime, every: int = 1) -> datetime:
    """START_MINUTE past the start of the next slot (never later in the current one)."""
    return slot_start(now, every) + timedelta(hours=every, minutes=START_MINUTE)


def another_run_waiting(repo: str, workflow: str, this_run: str) -> bool:
    runs = _api("GET", f"/repos/{repo}/actions/workflows/{workflow}/runs?per_page=10")["workflow_runs"]
    return any(str(r.get("id")) != this_run and r.get("status") in WAITING for r in runs)


def main(now_fn=lambda: datetime.now(timezone.utc), sleep=time.sleep) -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    workflow = os.environ.get("WORKFLOW_FILE", "newsbot.yml")
    this_run = os.environ.get("GITHUB_RUN_ID", "")
    ref = os.environ.get("GITHUB_REF_NAME") or "main"

    target = next_start(now_fn(), every_hours())
    print(f"Next run starts at {target:%H:%M} UTC (one post every {every_hours()} hours).")
    while True:
        left = (target - now_fn()).total_seconds()
        if left <= 0:
            break
        try:
            if another_run_waiting(repo, workflow, this_run):
                print("Another run of this workflow is waiting to start; it takes over the chain.")
                return 0
        except Exception as exc:  # noqa: BLE001 - keep waiting; starting the next run matters more
            print(f"Could not check for waiting runs ({type(exc).__name__}); still waiting.")
        sleep(min(60.0, left))

    for attempt in range(1, 4):
        try:
            _api("POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
                 {"ref": ref, "inputs": {"hourly": "true"}})
            print("Started the next run.")
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"Could not start the next run ({type(exc).__name__}: {exc}); attempt {attempt}/3.")
            sleep(30)
    print("::error::Could not start the next run; the backup schedule will restart the bot.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
