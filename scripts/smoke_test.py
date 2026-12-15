"""End-to-end deployment smoke test script (opt-in live Gemini verification)."""

import argparse
import os
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a running LLM Gateway deployment.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Gateway base URL.")
    parser.add_argument(
        "--skip-completion",
        action="store_true",
        help="Verify health, auth rejection, and key creation without calling Gemini.",
    )
    args = parser.parse_args()

    admin_key = os.getenv("ADMIN_API_KEY", "").strip()
    if not admin_key:
        print("Error: ADMIN_API_KEY environment variable must be set.", file=sys.stderr)
        return 1

    base = args.base_url.rstrip("/")
    with httpx.Client(timeout=30.0) as client:
        # 1. Health & readiness
        health = client.get(f"{base}/health")
        assert health.status_code == 200, f"/health failed: {health.status_code} {health.text}"
        ready = client.get(f"{base}/ready")
        assert ready.status_code == 200, f"/ready failed: {ready.status_code} {ready.text}"
        print("[OK] /health and /ready")

        # 2. Unauthorized rejection
        unauth = client.post(
            f"{base}/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "Hello"}]},
        )
        assert unauth.status_code == 401, f"Expected 401 without key, got {unauth.status_code}"
        print("[OK] Unauthorized request rejected with 401")

        # 3. Issue a 1-request virtual key
        issued = client.post(
            f"{base}/admin/keys",
            headers={"Authorization": f"Bearer {admin_key}"},
            json={"name": "smoke-test-key", "request_budget": 1},
        )
        assert issued.status_code == 201, f"Create key failed: {issued.status_code} {issued.text}"
        key_data = issued.json()
        key_id = key_data["id"]
        virtual_key = key_data["api_key"]
        print(f"[OK] Issued virtual key {key_data['key_prefix']} (budget=1)")

        try:
            if not args.skip_completion:
                # 4. Real Gemini completion
                comp = client.post(
                    f"{base}/v1/chat/completions",
                    headers={"Authorization": f"Bearer {virtual_key}"},
                    json={
                        "messages": [
                            {"role": "system", "content": "Answer in one short sentence."},
                            {"role": "user", "content": "What does a PostgreSQL index do?"},
                        ],
                        "temperature": 0.2,
                        "max_tokens": 64,
                    },
                )
                assert comp.status_code == 200, (
                    f"Completion failed: {comp.status_code} {comp.text}"
                )
                comp_json = comp.json()
                print(f"[OK] Live completion succeeded (model={comp_json['model']})")

                # 5. Budget exhaustion check
                exhausted = client.post(
                    f"{base}/v1/chat/completions",
                    headers={"Authorization": f"Bearer {virtual_key}"},
                    json={
                        "messages": [
                            {"role": "user", "content": "Second request should block."}
                        ]
                    },
                )
                assert exhausted.status_code == 429, (
                    f"Expected 429 budget_exhausted, got {exhausted.status_code} {exhausted.text}"
                )
                assert exhausted.json()["error"]["code"] == "budget_exhausted"
                print("[OK] Over-budget request blocked with 429 budget_exhausted")

                # 6. Usage persistence check
                usage = client.get(
                    f"{base}/v1/usage",
                    headers={"Authorization": f"Bearer {virtual_key}"},
                )
                assert usage.status_code == 200, (
                    f"/v1/usage failed: {usage.status_code} {usage.text}"
                )
                summary = usage.json()["summary"]
                assert summary["total_admitted_requests"] == 1
                print(
                    f"[OK] Usage persisted: tokens={summary['total_tokens']}, "
                    f"paid_equiv=${summary['equivalent_paid_cost_usd']}"
                )
        finally:
            # 7. Always revoke smoke-test key
            revoked = client.delete(
                f"{base}/admin/keys/{key_id}",
                headers={"Authorization": f"Bearer {admin_key}"},
            )
            assert revoked.status_code == 200, (
                f"Revoke failed: {revoked.status_code} {revoked.text}"
            )
            print("[OK] Revoked temporary smoke-test key")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
