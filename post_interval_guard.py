"""Decide whether this run should post now: one post per time slot, at most 3 tries per slot.

A slot is POST_EVERY_HOURS hours long (default 2) and starts at a UTC hour divisible by it
(00:00, 02:00, 04:00 ...). Scheduled runs (the chain started by schedule_next_run.py, and the
backup cron) go ahead only when:

1. the bot account has not published a post in the current slot;
2. no earlier run in this slot has already run the bot. That run made the slot's attempt:
   the workflow runs the bot and, if nothing was posted, retries it up to BOT_RETRIES times
   (default 2). After that the bot waits for the next slot.

If the latest post is less than MIN_GAP_MINUTES old (default 30; e.g. a retry posted at :50),
the run waits out the rest of the gap instead of skipping the slot.

A manual "Run workflow" click (with "hourly" unticked) always posts. If a check itself fails
(WordPress or the GitHub API slow or unreachable), the run goes ahead too: missing a post is
worse than an extra try.

Standard library only: it runs before Python dependencies are installed, so a skipped run
takes a few seconds. Writes run=true/false to $GITHUB_OUTPUT.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from schedule_next_run import every_hours, slot_start

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0 Safari/537.36")
RUN_STEP_NAME = "Run bot"


def _get_json(url: str, auth: str | None = None):
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if auth:
        headers["Authorization"] = auth
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def last_post_time() -> datetime | None:
    """When the bot account last published a post (None if it never did)."""
    base = os.environ["WP_BASE_URL"].rstrip("/")
    user = os.environ.get("WP_USERNAME", "")
    password = os.environ.get("WP_APP_PASSWORD", "")
    auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    me = _get_json(f"{base}/wp-json/wp/v2/users/me", auth)
    query = urllib.parse.urlencode({"author": int(me["id"]), "per_page": 1, "orderby": "date",
                                    "order": "desc", "status": "publish", "_fields": "id,date_gmt"})
    posts = _get_json(f"{base}/wp-json/wp/v2/posts?{query}", auth)
    if not posts:
        return None
    return datetime.fromisoformat(str(posts[0]["date_gmt"])).replace(tzinfo=timezone.utc)


def bot_already_ran_this_slot(now: datetime, every: int = 1) -> bool:
    """True when an earlier run in this slot got past this check and ran the bot."""
    repo = os.environ["GITHUB_REPOSITORY"]
    auth = "Bearer " + os.environ["GITHUB_TOKEN"]
    workflow = os.environ.get("WORKFLOW_FILE", "newsbot.yml")
    this_run = os.environ.get("GITHUB_RUN_ID", "")
    start = slot_start(now, every).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urllib.parse.urlencode({"created": f">={start}", "per_page": 30})
    runs = _get_json(f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?{query}", auth)
    for run in runs.get("workflow_runs") or []:
        if str(run.get("id")) == this_run:
            continue
        for job in (_get_json(run["jobs_url"], auth).get("jobs") or []):
            for step in job.get("steps") or []:
                if step.get("name") == RUN_STEP_NAME and step.get("conclusion") not in (None, "skipped"):
                    return True
    return False


def decide(hourly: bool, now: datetime, last_post_fn=last_post_time, ran_fn=bot_already_ran_this_slot,
           min_gap: int = 30, every: int = 2) -> tuple[bool, str, float]:
    """Return (run, reason, minutes to wait before running)."""
    if not hourly:
        return True, "manual run: posting now, without the schedule check", 0.0
    start = slot_start(now, every)
    try:
        last = last_post_fn()
    except Exception as exc:  # noqa: BLE001 - never block posting because the check failed
        return True, f"could not read the last post ({type(exc).__name__}); running anyway", 0.0
    if last is not None and last >= start:
        return False, f"already posted in this {every}-hour slot (at {last:%H:%M} UTC); skipping", 0.0
    note = ""
    try:
        if ran_fn(now, every):
            return False, "this slot's run and its retries already happened; waiting for the next slot", 0.0
    except Exception as exc:  # noqa: BLE001
        note = f" (could not check this slot's earlier runs: {type(exc).__name__})"
    if last is None:
        return True, f"no earlier post; running{note}", 0.0
    gap = (now - last).total_seconds() / 60
    wait = max(0.0, min_gap - gap)
    when = f"last post at {last:%H:%M} UTC"
    if wait:
        return True, f"no post yet this slot ({when}); waiting {wait:.0f} min to keep a {min_gap}-min gap{note}", wait
    return True, f"no post yet this slot ({when}); running{note}", 0.0


def main() -> int:
    try:
        min_gap = int(os.environ.get("MIN_GAP_MINUTES") or 30)
    except ValueError:
        min_gap = 30
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    hourly = event == "schedule" or os.environ.get("HOURLY", "").strip().lower() == "true"
    run, why, wait = decide(hourly, datetime.now(timezone.utc), min_gap=min_gap, every=every_hours())
    print(f"Schedule check: {why}")
    if run and wait > 0:
        time.sleep(wait * 60)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
