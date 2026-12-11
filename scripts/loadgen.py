"""Send steady traffic to ShipSafe and show which version answered.

Usage:  python scripts/loadgen.py [--url http://localhost:8080] [--rps 10]

Run `make forward` in another terminal first so localhost:8080 reaches the gateway.
Uses only the Python standard library.
"""

import argparse
import collections
import json
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(NoRedirect)


def call(method, url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.headers.get("X-App-Version", "?"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("X-App-Version", "?"), b""
    except (urllib.error.URLError, TimeoutError):
        return 0, "unreachable", b""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8080")
    p.add_argument("--rps", type=float, default=10)
    args = p.parse_args()

    codes = []
    window = collections.Counter()
    errors = collections.Counter()
    last_print = time.monotonic()
    i = 0
    print(f"Sending ~{args.rps} req/s to {args.url}  (Ctrl+C to stop)")
    while True:
        i += 1
        if i % 5 == 1 or not codes:
            status, version, body = call("POST", f"{args.url}/shorten",
                                         {"url": f"https://example.com/{i}"})
            if status == 201:
                codes.append(json.loads(body)["code"])
                codes = codes[-200:]
        else:
            status, version, _ = call("GET", f"{args.url}/{codes[i % len(codes)]}")

        window[version] += 1
        if status >= 500 or status == 0:
            errors[version] += 1

        if time.monotonic() - last_print >= 5:
            total = sum(window.values())
            parts = [f"{v}: {n * 100 / total:4.1f}% ({errors[v]} errors)" for v, n in sorted(window.items())]
            print(" | ".join(parts))
            window.clear()
            errors.clear()
            last_print = time.monotonic()
        time.sleep(1 / args.rps)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
