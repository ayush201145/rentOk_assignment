"""CLI helper to issue a limited-budget virtual key via the admin API."""

import argparse
import os
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a virtual API key on the LLM Gateway.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Gateway base URL.")
    parser.add_argument("--name", default="rentok-demo", help="Display name for the virtual key.")
    parser.add_argument("--budget", type=int, default=10, help="Lifetime request budget.")
    args = parser.parse_args()

    admin_key = os.getenv("ADMIN_API_KEY", "").strip()
    if not admin_key:
        print("Error: ADMIN_API_KEY environment variable must be set.", file=sys.stderr)
        return 1

    url = f"{args.base_url.rstrip('/')}/admin/keys"
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {admin_key}"},
        json={"name": args.name, "request_budget": args.budget},
        timeout=15.0,
    )
    if resp.status_code != 201:
        print(f"Failed ({resp.status_code}): {resp.text}", file=sys.stderr)
        return 1

    data = resp.json()
    print(f"Key ID:         {data['id']}")
    print(f"Name:           {data['name']}")
    print(f"Prefix:         {data['key_prefix']}")
    print(f"Request Budget: {data['request_budget']}")
    print(f"Virtual Key:    {data['api_key']}  (store securely; shown once)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
