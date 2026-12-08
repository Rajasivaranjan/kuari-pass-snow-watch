"""Decide whether the hosted site needs a rebuild: yes when its data is at least MAX_AGE minutes old.

Usage: python needs_rebuild.py <site_url> [max_age_minutes]
Prints "build=true" or "build=false" (append to $GITHUB_OUTPUT); the reason goes to stderr.
If the published time can't be read, it says build=true, so a broken check never stops updates.
"""

import re
import sys
import time
import urllib.request
from datetime import datetime, timezone

site = sys.argv[1].rstrip("/")
max_age = float(sys.argv[2]) if len(sys.argv) > 2 else 170.0
try:
    req = urllib.request.Request(f"{site}/config.js?t={int(time.time())}", headers={"User-Agent": "KuariPassSnowWatch/1.0"})
    text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", errors="replace")
    generated = datetime.fromisoformat(re.search(r'"generated_at":\s*"([^"]+)"', text).group(1))
    age = (datetime.now(timezone.utc) - generated).total_seconds() / 60
    build = age >= max_age
    print(f"Published data is {age:.0f} minutes old (rebuild at {max_age:.0f}): {'rebuilding' if build else 'still fresh'}", file=sys.stderr)
except Exception as exc:  # unreachable site, first deploy, changed format...
    print(f"Could not read when the published data was made ({exc}); rebuilding", file=sys.stderr)
    build = True
print(f"build={'true' if build else 'false'}")
