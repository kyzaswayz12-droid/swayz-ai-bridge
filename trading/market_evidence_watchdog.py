"""Send one Slack alert per incident when evidence-copy work is stale."""
import argparse
import json
from pathlib import Path
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


def alert(directory, webhook, now):
    heartbeats = directory / "copy-heartbeats"
    times = heartbeats.read_text().splitlines() if heartbeats.exists() else []
    age = now - int(times[-1]) if times else None
    started = directory / "copy-watch-started"
    if age is None and started.exists() and 0 <= now - int(started.read_text()) <= 15 * 60:
        print("Waiting for first fresh evidence copy")
        return
    marker = directory / "copy-stale-alert-sent"
    if age is not None and 0 <= age <= 15 * 60:
        marker.unlink(missing_ok=True)
        print(f"Evidence copy age {age} seconds")
        return
    if marker.exists():
        return
    if not webhook.is_file():
        raise RuntimeError("Evidence copy is stale and Slack alert destination is unconfigured")
    address = webhook.read_text().strip()
    url = urlsplit(address)
    if url.scheme != "https" or url.netloc != "hooks.slack.com" or not url.path.startswith("/services/"):
        raise ValueError("Invalid Slack incoming webhook destination")
    state = f"The last successful copy was {age // 60} minutes ago." if age is not None and age >= 0 else "No valid copy heartbeat is available."
    message = {"text": f"Swayz paper trial evidence copy is stale on Droplet 2. {state}"}
    request = Request(address, data=json.dumps(message).encode(), headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            accepted = response.status == 200 and response.read(32).strip() == b"ok"
    except (HTTPError, URLError, OSError):
        raise RuntimeError("Slack rejected or could not receive the evidence alert") from None
    if not accepted:
        raise RuntimeError("Slack did not acknowledge the evidence alert")
    marker.touch()
    print("Evidence staleness alert delivered")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("webhook", type=Path)
    args = parser.parse_args()
    alert(args.directory, args.webhook, int(time.time()))


if __name__ == "__main__":
    main()
