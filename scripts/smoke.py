"""Manual live check against a real tenant. Not part of the test suite.

Signs in for real (browser), then exercises the paths that unit tests can only
simulate. Prints a pass/fail line per step and exits non-zero on the first failure.

    uv run scripts/smoke.py                 # read-only
    uv run scripts/smoke.py --mutate        # also creates and retires a test app
    uv run scripts/smoke.py --logout        # sign out at the end

Nothing here prints a token, code, or verifier.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from qlik_admin_mcp.auth.session import UserSessionProvider  # noqa: E402
from qlik_admin_mcp.auth.storage import SessionStore  # noqa: E402
from qlik_admin_mcp.client import QlikClient, configure_logging  # noqa: E402
from qlik_admin_mcp.config import Config  # noqa: E402
from qlik_admin_mcp.errors import QlikError  # noqa: E402
from qlik_admin_mcp.tools.data_products import QLIK_MAIN_TAB  # noqa: E402

failures: list[str] = []


def step(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"\n       {detail}" if detail else ""))
    if not ok:
        failures.append(label)


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mutate", action="store_true", help="create and retire a test app")
    parser.add_argument("--space-id", help="space for the --mutate app (personal if omitted)")
    parser.add_argument("--logout", action="store_true", help="sign out at the end")
    parser.add_argument("--data-product-id", help="id to use for the data-governance check")
    args = parser.parse_args(argv)

    load_dotenv()
    configure_logging("INFO")
    config = Config.from_env()
    print(f"tenant: {config.tenant_url}\nclient: {config.client_id}\n")

    store = SessionStore()
    session = UserSessionProvider(config, store)
    client = QlikClient(config, session)
    session.attach_transport(client)

    try:
        # 1. Sign in. Confirms the loopback redirect end to end, including the
        #    token exchange that unit tests can only mock.
        try:
            result = await session.login()
            step(
                f"sign-in ({result['status']})",
                True,
                f"as {result['user_name']} ({result['user_id']}), "
                f"scopes: {' '.join(result.get('scopes', []))}",
            )
        except QlikError as exc:
            step("sign-in", False, str(exc))
            return 1

        print(f"       session storage: {store.backend}")

        # 2. Identity.
        me = (await client.get("/api/v1/users/me")).json or {}
        step(
            "GET /api/v1/users/me",
            bool(me.get("id")),
            f"{me.get('name')} — {len(me.get('roles') or [])} role(s)",
        )
        is_admin = "TenantAdmin" in (me.get("roles") or [])
        print(f"       {'admin account' if is_admin else 'non-admin account'}")

        # 3. Refresh token durability: was one issued at all?
        current = session.current_session()
        step(
            "refresh token issued (offline_access honoured)",
            bool(current and current.refresh_token),
            "restart this script and it should not prompt the browser again",
        )

        # 4. A real read.
        spaces = await client.get("/api/v1/spaces", params={"limit": 1})
        step("GET /api/v1/spaces?limit=1", spaces.status == 200)

        # 5. Pagination against real data.
        merged = await client.get_all_pages("/api/v1/spaces", max_pages=5)
        step(
            "pagination (fetch_all)",
            "pageCount" in merged,
            f"{merged['itemCount']} space(s) over {merged['pageCount']} page(s), "
            f"truncated={merged['truncated']}",
        )

        # 6. The data-governance prefix, under a user token rather than an admin key.
        dp_id = args.data_product_id
        if not dp_id:
            items = await client.get(
                "/api/v1/items", params=[("resourceType", "dataproduct"), ("limit", "1")]
            )
            data = items.data
            dp_id = data[0].get("resourceId") if data else None
        if dp_id:
            try:
                product = await client.get(f"/api/data-governance/data-products/{dp_id}")
                record = product.json or {}
                step(
                    "GET /api/data-governance/data-products/{id}",
                    product.status == 200,
                    f"{record.get('name')} — {len(record.get('datasetIds') or [])} dataset(s)",
                )
            except QlikError as exc:
                step("GET /api/data-governance/data-products/{id}", False, str(exc))
        else:
            print("[SKIP] no data product visible to this account")

        # 7. The deny-list must stop the request locally.
        try:
            await client.get("/api/v1/api-keys")
            step("credential deny-list blocks /api/v1/api-keys", False, "request was allowed")
        except PermissionError as exc:
            step("credential deny-list blocks /api/v1/api-keys", True, str(exc)[:80])

        # 8. Recycle Bin visibility. Its absence is a valid tenant state, not a
        #    failure: only an admin can create that space, and qlikcloud_delete is
        #    designed to refuse and say so rather than hard-delete.
        bins = await client.get("/api/v1/spaces", params={"name": "Recycle Bin"})
        match = [s for s in bins.data if s.get("name") == "Recycle Bin"]
        if match:
            step("Recycle Bin space visible", True, match[0]["id"])
        else:
            print(
                "[WARN] no Recycle Bin space is visible to this account\n"
                "       qlikcloud_delete will refuse and tell the user to ask an admin "
                "to create it"
            )

        # 9. Optional mutation: create, script, verify, retire.
        if args.mutate:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            name = f"smoke-test-{stamp}"
            body: dict = {"attributes": {"name": name}}
            if args.space_id:
                body["attributes"]["spaceId"] = args.space_id
            created = await client.post("/api/v1/apps", json_body=body)
            app_id = ((created.json or {}).get("attributes") or {}).get("id")
            step(f"created app {name}", bool(app_id), app_id or created.text[:200])

            if app_id:
                script = QLIK_MAIN_TAB + "\n\n///$tab Script\n// smoke test\n"
                posted = await client.post(
                    f"/api/v1/apps/{app_id}/scripts", json_body={"script": script}
                )
                # GET /scripts returns a *version listing* under the "scripts" key,
                # not the script text, so it cannot be searched for tab markers.
                # What it does prove is that a version was persisted.
                fetched = await client.get(f"/api/v1/apps/{app_id}/scripts")
                versions = (fetched.json or {}).get("scripts") or []
                step(
                    "load script accepted and a version recorded",
                    posted.status == 200 and bool(versions),
                    f"POST {posted.status}, {len(versions)} version(s) listed",
                )

                retired = False
                if match:
                    try:
                        await client.put(
                            f"/api/v1/apps/{app_id}/space",
                            json_body={"spaceId": match[0]["id"]},
                        )
                        retired = True
                        step("app retired to the Recycle Bin", True, f"{name} ({app_id})")
                    except QlikError as exc:
                        # Seeing the space is not the same as being allowed to put
                        # content in it: retiring needs a contributor role there.
                        step(
                            "app retired to the Recycle Bin",
                            False,
                            f"{exc}\n       You can see the Recycle Bin but cannot move "
                            f"content into it. Check your role in space {match[0]['id']}.",
                        )
                if not retired:
                    # Never leave the throwaway app behind, whatever went wrong.
                    # Safe: created seconds ago by this script, never held anything.
                    await client.delete(f"/api/v1/apps/{app_id}")
                    print(f"       cleaned up the test app {app_id}")

        # 10. Sign out, checking server-side revocation.
        if args.logout:
            out = await session.logout()
            step(
                "logout revoked the token server-side",
                bool(out.get("revoked")),
                str(out.get("revoke_detail")),
            )
            if not out.get("revoked") and not is_admin:
                print("       note: non-admin self-revocation is the open residual in specs/000")
    finally:
        await client.aclose()

    print()
    if failures:
        print(f"{len(failures)} FAILURE(S): {', '.join(failures)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
