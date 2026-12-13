"""Decide whether a scheduled run should post now.

GitHub starts scheduled workflows late or not at all when it is busy: in December 2026 the
"every 2 hours" cron ran only 1 to 3 times a day, and the site went 16 hours without a post.
The workflow is therefore triggered every 15 minutes, and this check lets a scheduled run go
ahead only when the bot's latest published post is at least POST_INTERVAL_MINUTES old
(default 55). The result is about one post an hour, even when GitHub drops many of the
triggers.

Manual runs ("Run workflow") always go ahead. If the check itself fails (WordPress slow or
unreachable), the run goes ahead too: missing a post is worse than an early one.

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


def _get_json(url: str, auth: str | None = None):
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if auth:
        headers["Authorization"] = auth
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def minutes_since_last_post(now: datetime | None = None) -> float | None:
    """Minutes since the bot account's newest published post (None if it has none)."""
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
    last = datetime.fromisoformat(str(posts[0]["date_gmt"])).replace(tzinfo=timezone.utc)
    return ((now or datetime.now(timezone.utc)) - last).total_seconds() / 60


def decide(event: str, interval: int, age_fn=minutes_since_last_post) -> tuple[bool, str]:
    if event != "schedule":
        return True, f"{event or 'manual'} run: posting without the interval check"
    try:
        age = age_fn()
    except Exception as exc:  # noqa: BLE001 - never block posting because the check failed
        return True, f"interval check failed ({type(exc).__name__}); running anyway"
    if age is None:
        return True, "no earlier post by the bot account"
    if age < interval:
        return False, f"last bot post {age:.0f} min ago (< {interval}); skipping this run"
    return True, f"last bot post {age:.0f} min ago (>= {interval})"


def main() -> int:
    try:
        interval = int(os.environ.get("POST_INTERVAL_MINUTES") or 55)
    except ValueError:
        interval = 55
    run, why = decide(os.environ.get("GITHUB_EVENT_NAME", ""), interval)
    print(f"Posting interval check: {why}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
