"""Decide whether a scheduled run should post now: one post per hour, at most 3 tries per hour.

GitHub starts scheduled workflows late or not at all when it is busy: in December 2026 the
"every 2 hours" cron ran only 1 to 3 times a day and the site went many hours without a post.
The workflow is therefore triggered every 15 minutes, and this check lets a scheduled run go
ahead only when all of these hold:

1. the bot account has not published a post in the current hour (UTC);
2. its latest post is at least MIN_GAP_MINUTES old (default 30), so two posts never land
   minutes apart around the turn of the hour;
3. no earlier scheduled run in this hour has already run the bot. That run made the hour's
   attempt: the workflow runs the bot and, if nothing was posted, retries it up to
   BOT_RETRIES times (default 2). After that the bot waits for the next hour.

Manual runs ("Run workflow") always go ahead. If a check itself fails (WordPress or the
GitHub API slow or unreachable), the run goes ahead too: missing a post is worse than an
extra try.

Standard library only: it runs before Python dependencies are installed, so a skipped run
takes a few seconds. Writes run=true/false to $GITHUB_OUTPUT.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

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


def bot_already_ran_this_hour(now: datetime) -> bool:
    """True when an earlier scheduled run in this UTC hour got past this check and ran the bot."""
    repo = os.environ["GITHUB_REPOSITORY"]
    auth = "Bearer " + os.environ["GITHUB_TOKEN"]
    workflow = os.environ.get("WORKFLOW_FILE", "newsbot.yml")
    this_run = os.environ.get("GITHUB_RUN_ID", "")
    hour_start = now.replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urllib.parse.urlencode({"event": "schedule", "created": f">={hour_start}", "per_page": 20})
    runs = _get_json(f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?{query}", auth)
    for run in runs.get("workflow_runs") or []:
        if str(run.get("id")) == this_run:
            continue
        for job in (_get_json(run["jobs_url"], auth).get("jobs") or []):
            for step in job.get("steps") or []:
                if step.get("name") == RUN_STEP_NAME and step.get("conclusion") not in (None, "skipped"):
                    return True
    return False


def decide(event: str, now: datetime, last_post_fn=last_post_time, ran_fn=bot_already_ran_this_hour,
           min_gap: int = 30) -> tuple[bool, str]:
    if event != "schedule":
        return True, f"{event or 'manual'} run: posting without the hourly check"
    try:
        last = last_post_fn()
    except Exception as exc:  # noqa: BLE001 - never block posting because the check failed
        return True, f"could not read the last post ({type(exc).__name__}); running anyway"
    if last is not None:
        if last.strftime("%Y%m%d%H") == now.strftime("%Y%m%d%H"):
            return False, f"already posted this hour (at {last:%H:%M} UTC); skipping"
        gap = (now - last).total_seconds() / 60
        if gap < min_gap:
            return False, f"last post only {gap:.0f} min ago (< {min_gap}); skipping"
    try:
        if ran_fn(now):
            return False, "this hour's run and its retries already happened; waiting for the next hour"
    except Exception as exc:  # noqa: BLE001
        return True, f"could not check this hour's earlier runs ({type(exc).__name__}); running anyway"
    when = f"{last:%H:%M} UTC" if last else "never"
    return True, f"no post yet this hour (last post: {when}); running"


def main() -> int:
    try:
        min_gap = int(os.environ.get("MIN_GAP_MINUTES") or 30)
    except ValueError:
        min_gap = 30
    run, why = decide(os.environ.get("GITHUB_EVENT_NAME", ""), datetime.now(timezone.utc), min_gap=min_gap)
    print(f"Hourly check: {why}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
