#!/usr/bin/env python3
"""One command to check the whole project. It never touches your own database: the server it
starts runs on a temporary SQLite file loaded with the committed dataset.

    python scripts/robustness_check.py                  # tests + benchmark + safety checks
    python scripts/robustness_check.py --update-readme  # also write the results into README.md
    python scripts/robustness_check.py --skip-tests --runs 500

  1. Tests        pytest -v, with a pass/fail summary
  2. Benchmark    latency of GET /api/toilets/nearby over HTTP: min, median, p95 (ms)
  3. Secrets      looks for passwords, tokens and private keys in every file git tracks
  4. Server errors sends hostile input to every API route; any 5xx answer is a failure

The exit code is 0 only if everything passes. The benchmark has no pass mark, because the
numbers depend on the machine.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import math
import os
import platform
import random
import re
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.localities import LOCALITIES  # noqa: E402

SEED = ROOT / "data" / "seed" / "toilets_merged.csv"
NEARBY = "/api/toilets/nearby"

SCENARIOS = [
    ("2 km, no filters", {"radius_meters": 2000}),
    ("2 km, women", {"radius_meters": 2000, "gender": "women"}),
    ("5 km, women + public access", {"radius_meters": 5000, "gender": "women", "access": "public"}),
    ("5 km, rated 3+", {"radius_meters": 5000, "min_rating": 3}),
    ("10 km, wheelchair", {"radius_meters": 10_000, "wheelchair": True}),
    ("10 km, no filters, 300 results", {"radius_meters": 10_000, "limit": 300}),
]


# ------------------------------------------------------------------ 1. tests
def run_tests() -> tuple[bool, str]:
    out = subprocess.run([sys.executable, "-m", "pytest", "-v"], cwd=ROOT, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    print(out.stdout)
    last = out.stdout.strip().splitlines()[-1].strip("= ")
    return out.returncode == 0, last


# ------------------------------------------------------------------ server on a temporary database
def add_reviews(repo, n: int) -> None:
    """Synthetic ratings (temporary database only), so the rating engine has work to do."""
    rnd = random.Random(1)
    ids = [r[0] for r in repo._conn().execute("SELECT id FROM toilets")]
    with repo._conn() as c:
        c.executemany(
            "INSERT INTO toilet_reviews (toilet_id, rating, near_toilet, reporter_hash, created_at) "
            "VALUES (?, ?, ?, 'benchmark', strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))",
            [(rnd.choice(ids), rnd.randint(1, 5), rnd.random() < 0.7, f"-{rnd.randint(0, 400)} days") for _ in range(n)])


class Server:
    """The real app under uvicorn, on a free local port."""

    def __init__(self, folder: str, reviews: int):
        from app.db import SQLiteRepo
        from app.seed import read_csv, upsert
        db = Path(folder) / "check.db"
        repo = SQLiteRepo(str(db))
        upsert(repo, read_csv(SEED), deactivate_missing=False)
        add_reviews(repo, reviews)
        repo._conn().close()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.log_path = Path(folder) / "server.log"
        self.log = self.log_path.open("w")
        # High rate limit: the hostile-input check sends many reports from one address.
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}", "SEED_CSV": "", "RATE_LIMIT_MAX": "100000"}
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),
                                      "--no-access-log"], cwd=ROOT, env=env, stdout=self.log, stderr=self.log)

    def __enter__(self):
        for _ in range(100):
            try:
                if httpx.get(self.url + "/api/health", timeout=2).is_success:
                    return self
            except httpx.TransportError:
                pass
            if self.proc.poll() is not None:
                break
            time.sleep(0.1)
        self.__exit__()
        sys.exit("The server did not start:\n" + self.log_path.read_text())

    def __exit__(self, *_):
        self.proc.terminate()
        self.proc.wait(10)
        self.log.close()


# ------------------------------------------------------------------ 2. benchmark
def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def benchmark(url: str, runs: int) -> list[tuple[str, float, float, float, float]]:
    results = []
    with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        for name, params in SCENARIOS:
            times, found = [], []
            places = itertools.cycle(LOCALITIES)      # a different part of the city each time
            for i in range(runs + 5):                 # the first 5 warm up and don't count
                place = next(places)
                start = time.perf_counter()
                r = client.get(NEARBY, params={"lat": place["lat"], "lng": place["lng"], **params})
                elapsed = (time.perf_counter() - start) * 1000
                r.raise_for_status()
                if i >= 5:
                    times.append(elapsed)
                    found.append(r.json()["total_in_radius"])
            results.append((name, statistics.mean(found), min(times), statistics.median(times), percentile(times, 95)))
    return results


def benchmark_table(results) -> str:
    lines = ["| Query | Toilets in radius (average) | Min | Median | p95 |", "|---|---:|---:|---:|---:|"]
    lines += [f"| {n} | {f:,.0f} | {a:.1f} ms | {b:.1f} ms | {c:.1f} ms |" for n, f, a, b, c in results]
    return "\n".join(lines)


# ------------------------------------------------------------------ 3. secrets
SECRET_PATTERNS = {
    "private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----",
    "AWS key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b",
    "Google API key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "Slack token": r"\bxox[abprs]-[0-9A-Za-z-]{10,}",
    "OpenAI/Anthropic/Stripe key": r"\b(?:sk|rk|pk)[-_](?:live|test|ant|proj)[-_][0-9A-Za-z_-]{16,}",
    "Neon/Cloudflare/Render token": r"\b(?:napi_|rnd_|cfut_)[0-9A-Za-z]{20,}",
    "database password": r"\bpostgres(?:ql)?://[^\s:/@]+:(?P<value>[^\s@]+)@",
    "hard-coded secret": r"(?i)\b[\w-]*(?:secret|password|passwd|api_?key|auth_?token|access_?token|salt)\b[\"']?\s*[:=]\s*"
                         r"[\"']?(?P<value>[A-Za-z0-9+/_.-]{12,})",
}
# Documentation examples and the deliberately public development defaults.
PLACEHOLDER = re.compile(r"(?i)^(x+|pass(word)?|toilets|postgres|dev-salt-change-me|change-me[\w-]*|settings\..*|os\.environ.*)$")


def scan_secrets() -> list[str]:
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    found = []
    for name in filter(None, files.split("\0")):
        path = ROOT / name
        if not path.is_file():
            continue
        if path.name == ".env" or path.suffix in (".pem", ".key", ".p12"):
            found.append(f"{name}: this kind of file should not be committed")
        for n, line in enumerate(path.read_bytes().decode("utf-8", "ignore").splitlines(), 1):
            for kind, pattern in SECRET_PATTERNS.items():
                for m in re.finditer(pattern, line):
                    if not PLACEHOLDER.match(m.groupdict().get("value") or ""):
                        found.append(f"{name}:{n}: possible {kind}")   # never print the value itself
    return found


# ------------------------------------------------------------------ 4. server errors
BAD_VALUES = ["", "abc", "nan", "inf", "-1", "0", "1e400", "9" * 40, "\0", "' OR 1=1 --", "<script>", "🚻", "null"]
BAD_BODIES = [b"", b"{", b"[]", b"null", b"\xff\xfe", b"[" * 50_000, b'{"rating": NaN}', b'{"rating": 1e999}',
              b'{"rating": 99999999999999999999999}', b'{"comment": "\\ud800", "rating": 3}',
              b'{"fee_status": "\\ud800"}', b'{"fee_amount_inr": NaN}', b'{"reporter_lat": Infinity}',
              b'{"website": {"a": 1}}', b'{"form_elapsed_ms": 1e999}',
              b'{"rating": 3, "comment": "a\\u0000b", "form_elapsed_ms": 5000}',
              b'{"rating": 3, "comment": "\'); DROP TABLE toilets; --", "form_elapsed_ms": 5000}',
              b'{"rating": 3, "reporter_lat": 90, "reporter_lng": 180, "form_elapsed_ms": 5000}']


def probe_errors(url: str) -> tuple[int, list[str]]:
    sent, failures = 0, []
    with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        def send(method, path, **kw):
            nonlocal sent
            sent += 1
            try:
                result = client.request(method, path, **kw).status_code
            except httpx.TransportError as exc:      # no answer at all is as bad as a 500
                result = type(exc).__name__
            if not isinstance(result, int) or result >= 500:
                failures.append(f"{result} {method} {path} {str(kw)[:120]}")

        for path, methods in client.get("/openapi.json").json()["paths"].items():
            for method, spec in methods.items():
                params = [p for p in spec.get("parameters", []) if p["in"] == "query"]
                in_path = "{" in path
                bodies = BAD_BODIES if "requestBody" in spec else [None]
                urls = [re.sub(r"{\w+}", str(v), path) for v in (1, 0, -1, 2**63 - 1, 2**63, 10**30, "abc", "%00")] \
                    if in_path else [path]
                for u, body in itertools.product(urls, bodies):
                    send(method.upper(), u, content=body, headers={"Content-Type": "application/json"})
                for p, value in itertools.product(params, BAD_VALUES):
                    send(method.upper(), path, params={"lat": 19.0, "lng": 72.84, p["name"]: value})
        ok = client.get("/api/health").json()
        if ok["toilets"] == 0:
            failures.append("the toilets table is empty after the probe")
    return sent, failures


# ------------------------------------------------------------------ README
def update_readme(results, runs: int, reviews: int) -> None:
    """Rewrites the text between the marker comments; everything else is left alone."""
    count = len(list(csv.DictReader(SEED.open(encoding="utf-8"))))
    blocks = {
        "count": f"**{count:,} toilet locations**",
        "benchmark": f"{benchmark_table(results)}\n\n"
                     f"Measured on {date.today().isoformat()}: {runs} requests per row over local HTTP, one at a time, "
                     f"cycling through {len(LOCALITIES)} areas of Mumbai and Thane; {count:,} toilets and {reviews:,} synthetic "
                     f"ratings in SQLite {sqlite3.sqlite_version}; Python {platform.python_version()} on a "
                     f"{os.cpu_count()}-core {platform.system()} machine.",
    }
    path = ROOT / "README.md"
    text = path.read_text(encoding="utf-8")
    for name, new in blocks.items():
        sep = "\n" if "\n" in new else ""
        text, n = re.subn(rf"(<!-- {name}:start -->).*?(<!-- {name}:end -->)",
                          lambda m: m.group(1) + sep + new + sep + m.group(2), text, flags=re.S)
        if not n:
            sys.exit(f"README.md has no <!-- {name}:start --> marker")
    path.write_text(text, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=100, help="requests per benchmark query (default 100)")
    ap.add_argument("--reviews", type=int, default=5000, help="synthetic ratings in the temporary database")
    ap.add_argument("--skip-tests", action="store_true")
    ap.add_argument("--update-readme", action="store_true", help="write the count and benchmark into README.md")
    args = ap.parse_args()

    summary = []
    if not args.skip_tests:
        ok, line = run_tests()
        summary.append((ok, "Tests", line))
    with tempfile.TemporaryDirectory() as folder, Server(folder, args.reviews) as server:
        results = benchmark(server.url, args.runs)      # before the probe, which writes to the database
        sent, failures = probe_errors(server.url)
    print(f"GET {NEARBY}, {args.runs} requests per query\n{benchmark_table(results)}\n")
    leaks = scan_secrets()
    summary.append((not leaks, "Secrets", f"{len(leaks)} possible secrets in tracked files"))
    summary.append((not failures, "Server errors", f"{len(failures)} errors from {sent} hostile requests"))
    for problem in leaks + failures:
        print(f"  ! {problem}")
    if args.update_readme:
        update_readme(results, args.runs, args.reviews)
        print("README.md updated\n")
    for ok, name, detail in summary:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    sys.exit(0 if all(ok for ok, *_ in summary) else 1)


if __name__ == "__main__":
    main()
