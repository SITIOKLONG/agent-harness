# Host website review timer

The independent host timer runs a read-only Chromium journey every five
minutes as the nonlogin `agent-harness-review` account. The only required
credentials are the root-owned `/etc/agent-harness/website-review.env`
values `DASHBOARD_USER` and `DASHBOARD_PASSWORD`. They are sent to the
review process in its environment, not in its command line or receipt.
The Chromium child does not inherit those variables.

Provision pinned Playwright and its matching Chromium headless shell in
the root-owned directory `/usr/local/libexec/agent-harness-website-review`.
Stage installations as the unprivileged reviewer. The installed Python,
browser and reviewed scripts are not writable by that account. The
publisher drops privileges before executing the browser code. The one
configured origin is `http://10.37.138.81:8000`, and the project inspected
is exactly `agent-harness`.

Install the approved revision's reviewed scripts and the standalone
`harness-website-review.service` and `harness-website-review.timer`.
Run the service once after the dashboard release is healthy, then enable
the timer. This does not restart the main API.

The browser permits only GET/HEAD requests to the configured origin.
It reads the project card, scoped roster and topology, checks desktop and
mobile layout, and opens then leaves the Work view without submitting
anything. The host attests it as
`/var/lib/agent-harness/website-review/latest.json` with fixed check IDs
and descriptions. Browser errors and timeouts are shown as
`unavailable`, never as a passing review. Only that receipt is retained.
