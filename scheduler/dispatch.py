"""One Railway cron tick. The Telegram bot and its state stay in GitHub."""
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "divnomorskoe1989/tibosay-monitor"
ENDPOINT = f"https://api.github.com/repos/{REPO}/actions/workflows/tibosay.yml/dispatches"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward a credential to a redirect destination.


def dispatch(token, opener):
    if not re.fullmatch(r"github_pat_[A-Za-z0-9_]+", token):
        raise RuntimeError("Set GH_DISPATCH_TOKEN to a fine-grained token in Railway Variables")
    req = Request(ENDPOINT, method="POST",
                  data=json.dumps({"ref": "main", "inputs": {"origin": "railway"}}).encode(),
                  headers={"Authorization": "Bearer " + token,
                           "Accept": "application/vnd.github+json",
                           "Content-Type": "application/json",
                           "X-GitHub-Api-Version": "2026-03-10",
                           "User-Agent": "TiboSay-Scheduler/1.0"})
    try:
        # Never blindly retry a POST. The next 15-minute tick is independent.
        with opener.open(req, timeout=20) as r:
            if r.status == 204:
                return None
            if r.status == 200:
                data = json.loads(r.read(65536))
                if isinstance(data, dict) and type(data.get("workflow_run_id")) is int:
                    return data["workflow_run_id"]
            raise RuntimeError("GitHub did not confirm dispatch")
    except HTTPError as exc:
        raise RuntimeError(f"GitHub HTTP {exc.code}. Check token scope, expiry and workflow.") from None
    except (OSError, URLError, ValueError):
        raise RuntimeError("GitHub network error or invalid response") from None


def main():
    try:
        run_id = dispatch(os.environ.get("GH_DISPATCH_TOKEN", "").strip(), build_opener(NoRedirect()))
    except RuntimeError as err:
        print(err, file=sys.stderr)
        return 1
    print("GitHub accepted the dispatch request.")
    if run_id is not None:
        print(f"https://github.com/{REPO}/actions/runs/{run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
