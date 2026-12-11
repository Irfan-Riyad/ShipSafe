"""Print recent log lines from Loki, through a temporary kubectl port-forward.

Usage:  python scripts/loki-query.py '<LogQL query>' [--minutes 5] [--limit 20]
Example: python scripts/loki-query.py '{app="shipsafe-operator"} |= "Rolling back"' --minutes 30

Uses only the Python standard library (plus kubectl on the PATH).
"""

import argparse
import json
import subprocess
import time
import urllib.parse
import urllib.request

PORT = 3100


def main():
    p = argparse.ArgumentParser()
    p.add_argument("query")
    p.add_argument("--minutes", type=int, default=5)
    p.add_argument("--limit", type=int, default=20)
    args = p.parse_args()

    forward = subprocess.Popen(
        ["kubectl", "-n", "logging", "port-forward", "svc/loki", f"{PORT}:3100"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(3)
        start_ns = int((time.time() - args.minutes * 60) * 1e9)
        params = urllib.parse.urlencode({"query": args.query, "start": start_ns, "limit": args.limit})
        url = f"http://localhost:{PORT}/loki/api/v1/query_range?{params}"
        with urllib.request.urlopen(url, timeout=15) as r:
            result = json.load(r)["data"]["result"]
        lines = sorted((ts, line) for stream in result for ts, line in stream["values"])
        for _, line in lines:
            print(line)
        if not lines:
            print(f"No matching logs in the last {args.minutes} minutes.")
    finally:
        forward.terminate()


if __name__ == "__main__":
    main()
