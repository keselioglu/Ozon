"""Shared Ozon Seller API client: call(method_path, payload) -> JSON.

Retries (task #245): Ozon sometimes resets connections (WinError 10054) for about 30-45 s,
seen around 05:00 on 5 of 10 price-job days (2026-11-25..12-03). A network error or HTTP
429/5xx is therefore retried with waits of RETRY_DELAYS_S (2/5/10/20/30/60 s, 7 attempts,
about 2 minutes), with no wait after the last attempt, and each retry is noted on stderr
(never stdout, which some callers parse; never the credentials). Any other 4xx raises at once.
Before task #245 there were 3 attempts about 6 s apart, so refresh_prices.py crashed and the
price job skipped M&S (exit 3).
"""
import os
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://api-seller.ozon.ru"
CLIENT_ID = os.environ.get("OZON_CLIENT_ID")
API_KEY = os.environ.get("OZON_API_KEY")

# Wait (seconds) before attempt 2, 3, ...; default attempts = len + 1 (= 7, ~127 s of waiting).
RETRY_DELAYS_S = (2, 5, 10, 20, 30, 60)

_sleep = time.sleep   # tests patch this; never time.sleep globally


def _headers():
    return {
        "Client-Id": CLIENT_ID,
        "Api-Key": API_KEY,
        "Content-Type": "application/json",
    }


def _retry_delay(failed_attempt):
    """Wait after the failed_attempt-th (1-based) attempt; the last delay repeats."""
    return RETRY_DELAYS_S[min(failed_attempt, len(RETRY_DELAYS_S)) - 1]


def _note_retry(method_path, attempt, attempts, error, delay):
    """One short line on stderr per retry. Never raises."""
    try:
        short = " ".join(str(error).split())[:200]
        print(f"  ! Ozon {method_path} attempt {attempt}/{attempts} failed ({short}), "
              f"retrying in {delay}s", file=sys.stderr, flush=True)
    except Exception:
        pass


def call(method_path, payload=None, retries=None):
    """POST to an Ozon Seller API method.

    Network errors and HTTP 429/5xx are retried (RETRY_DELAYS_S); other 4xx raise at once.
    retries = number of attempts (default len(RETRY_DELAYS_S) + 1).
    """
    if not CLIENT_ID or not API_KEY:
        raise RuntimeError("OZON_CLIENT_ID / OZON_API_KEY missing. Put them in .env (see .env.example).")

    attempts = len(RETRY_DELAYS_S) + 1 if retries is None else max(1, int(retries))
    url = f"{BASE_URL}{method_path}"
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(url, json=payload or {}, headers=_headers(), timeout=30)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
            elif resp.status_code >= 400:
                raise RuntimeError(f"Ozon API error {resp.status_code} on {method_path}: {resp.text[:500]}")
            else:
                return resp.json()
        except requests.exceptions.RequestException as e:
            last_error = str(e)
        if attempt < attempts:
            delay = _retry_delay(attempt)
            _note_retry(method_path, attempt, attempts, last_error, delay)
            _sleep(delay)
    raise RuntimeError(f"Failed after {attempts} attempts calling {method_path}: {last_error}")


def check_connection():
    """Cheap read-only call to confirm credentials work."""
    return call("/v2/warehouse/list")
