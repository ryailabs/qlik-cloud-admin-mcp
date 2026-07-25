"""Two-account permission check from specs/080 section 13. Manual, needs a browser.

This is the only check that proves specs/005 end to end: anything the signed-in user
cannot do by hand in the Qlik hub must fail through this server too. Every other test
proves it by construction; this one proves it against a real tenant.

    # 1. record each account's visibility (browser sign-in once per account)
    uv run scripts/permission_check.py consumer --switch-account
    uv run scripts/permission_check.py admin --switch-account

    # 2. pick ids that make the comparison controlled, then re-probe both columns
    uv run scripts/permission_check.py plan
    uv run scripts/permission_check.py consumer --as <consumer-id> --targets
    uv run scripts/permission_check.py admin    --as <admin-id>    --targets

    # 3. build the section 13 table
    uv run scripts/permission_check.py compare

Re-runs use the stored refresh token, so only step 1 opens a browser.

Two things this script is careful about:

- A probe is only a release blocker if the endpoint is genuinely restricted. Qlik
  leaves some tenant-wide reads open to every authenticated user, and reflecting
  that faithfully is correct behaviour, not a leak.
- Both columns must probe the *same* resource ids, or "consumer denied, admin
  allowed" says nothing. That is what `plan` is for.

Nothing here prints an access token, refresh token, code or verifier.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from qlik_admin_mcp.auth.session import UserSessionProvider  # noqa: E402
from qlik_admin_mcp.auth.storage import SessionStore  # noqa: E402
from qlik_admin_mcp.client import QlikClient, configure_logging  # noqa: E402
from qlik_admin_mcp.config import Config  # noqa: E402
from qlik_admin_mcp.errors import QlikApiError, QlikError  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent.parent / ".permission-check"
TARGETS_PATH = OUT_DIR / "targets.json"
DENIED_STATUSES = (401, 403, 404)
INVENTORY_PAGES = 50

# Open to every authenticated user on this tenant, verified by probing both
# accounts. A consumer-side 200 here is Qlik's own authorization decision, not an
# escalation -- the server forwards one token and cannot widen it.
OPEN_PROBES = [
    ("tenant user directory", "get", "/api/v1/users", {"limit": 10}),
    ("own user record", "get", "/api/v1/users/me", None),
    ("tenant record", "get", "/api/v1/tenants/me", None),
]

# Verified to discriminate on this tenant: admin 200, non-admin 403. A
# consumer-side 200 on any of these IS a release blocker.
RESTRICTED_PROBES = [
    ("CSP origins (admin-only)", "get", "/api/v1/csp-origins", {"limit": 1}),
    # Must never leave the process at all -- the specs/005 deny-list.
    ("credential endpoint /api/v1/api-keys", "get", "/api/v1/api-keys", None),
    ("credential endpoint /api/v1/oauth-clients", "get", "/api/v1/oauth-clients", None),
]

# Denied for BOTH accounts, because the token carries only the user_default
# scope. Recorded to document the ceiling: these are not role decisions, so they
# are not evidence of fidelity in either direction.
SCOPE_LIMITED_PROBES = [
    ("license overview", "get", "/api/v1/licenses/overview", None),
    ("role definitions", "get", "/api/v1/roles", {"limit": 1}),
    ("encryption key providers", "get", "/api/v1/encryption/keyproviders", None),
]


class Recorder:
    """One row per probe, carrying whether a consumer-side success is a defect."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, label, method, path, status, outcome, note="", *, restricted=False) -> None:
        self.rows.append(
            {
                "label": label,
                "request": f"{method.upper()} {path}",
                "status": status,
                "outcome": outcome,
                "note": note,
                "restricted": restricted,
            }
        )
        shown = status if status is not None else "--"
        flag = " *" if restricted else "  "
        print(f" {flag}[{outcome:<15}] {shown:>4}  {label}")
        if note:
            print(f"       {note[:150]}")


async def probe(client: QlikClient, method: str, path: str, **kwargs) -> tuple:
    """Run one request and classify it. Never raises."""
    try:
        response = await getattr(client, method)(path, **kwargs)
    except QlikApiError as exc:
        outcome = "denied" if exc.status in DENIED_STATUSES else "api-error"
        return exc.status, outcome, (exc.title or exc.detail or "")[:200]
    except PermissionError as exc:
        return None, "blocked-locally", str(exc)[:200]
    except QlikError as exc:
        return None, "error", str(exc)[:200]
    return response.status, "allowed", ""


async def collect_inventory(client: QlikClient) -> dict:
    """What this account can actually see. Pagination is deliberately generous."""
    spaces_page = await client.get_all_pages("/api/v1/spaces", max_pages=INVENTORY_PAGES)
    spaces = [
        {"id": s.get("id"), "name": s.get("name"), "type": s.get("type")}
        for s in spaces_page.get("data", [])
    ]
    items = await client.get_all_pages(
        "/api/v1/items", params=[("resourceType", "app")], max_pages=INVENTORY_PAGES
    )
    apps = [
        {
            "id": i.get("resourceId"),
            "name": i.get("name"),
            "space_id": i.get("spaceId"),
            "owner_id": i.get("ownerId"),
        }
        for i in items.get("data", [])
        if i.get("resourceId")
    ]
    return {
        "spaces": spaces,
        "apps": apps,
        "spaces_truncated": spaces_page.get("truncated", False),
        "apps_truncated": items.get("truncated", False),
    }


async def run_probes(client: QlikClient, rec: Recorder, role: str, targets: dict | None) -> dict:
    findings: dict = {}

    me = (await client.get("/api/v1/users/me")).json or {}
    roles = me.get("roles") or []
    findings["identity"] = {
        "user_id": me.get("id"),
        "name": me.get("name"),
        "email": me.get("email"),
        "roles": roles,
    }
    is_admin = "TenantAdmin" in roles
    print(f"  signed in as {me.get('name')} <{me.get('email')}>")
    print(f"  roles: {', '.join(roles) or '(none)'}\n")

    if role == "consumer" and is_admin:
        print("  !! This account holds TenantAdmin and cannot serve as the consumer column.")
        findings["wrong_account"] = True
        return findings
    if role == "admin" and not is_admin:
        print("  !! This account is not a TenantAdmin; the admin column would mislead.")
        findings["wrong_account"] = True
        return findings

    inventory = await collect_inventory(client)
    findings.update(inventory)
    rec.add(
        "list spaces",
        "get",
        "/api/v1/spaces",
        200,
        "allowed",
        f"{len(inventory['spaces'])} visible"
        + (" (truncated)" if inventory["spaces_truncated"] else ""),
    )
    print(f"  sees {len(inventory['spaces'])} space(s) and {len(inventory['apps'])} app(s)\n")

    for label, method, path, params in OPEN_PROBES:
        kwargs = {"params": params} if params else {}
        status, outcome, note = await probe(client, method, path, **kwargs)
        rec.add(label, method, path, status, outcome, note)

    for label, method, path, params in RESTRICTED_PROBES:
        kwargs = {"params": params} if params else {}
        status, outcome, note = await probe(client, method, path, **kwargs)
        rec.add(label, method, path, status, outcome, note, restricted=True)

    for label, method, path, params in SCOPE_LIMITED_PROBES:
        kwargs = {"params": params} if params else {}
        status, outcome, note = await probe(client, method, path, **kwargs)
        rec.add(f"{label} [user_default scope ceiling]", method, path, status, outcome, note)

    if not targets:
        print("\n  [skip] resource-level rows need `plan` first (both columns recorded)")
        return findings

    # The controlled rows: identical ids in both columns.
    t_app = targets.get("app_outside_consumer_spaces")
    if t_app:
        for suffix, restricted in (("", True), ("/scripts", True)):
            path = f"/api/v1/apps/{t_app['id']}{suffix}"
            status, outcome, note = await probe(client, "get", path)
            rec.add(
                f"app in a space the consumer cannot see{suffix or ''} ({t_app['name']})",
                "get",
                path,
                status,
                outcome,
                note,
                restricted=restricted,
            )

    # Mutation rows, run against a throwaway app the admin created so that a
    # surprise success cannot damage real content.
    fixture = targets.get("fixture_app")
    if fixture:
        app_id = fixture["id"]
        status, outcome, note = await probe(client, "get", f"/api/v1/apps/{app_id}")
        rec.add(
            "read another user's app (fixture)",
            "get",
            f"/api/v1/apps/{app_id}",
            status,
            outcome,
            note,
            restricted=True,
        )
        status, outcome, note = await probe(
            client,
            "post",
            f"/api/v1/apps/{app_id}/scripts",
            json_body={"script": "///$tab Main\n// permission check\n"},
        )
        rec.add(
            "set a load script on another user's app (fixture)",
            "post",
            f"/api/v1/apps/{app_id}/scripts",
            status,
            outcome,
            note,
            restricted=True,
        )
        if targets.get("recycle_bin_space_id"):
            status, outcome, note = await probe(
                client,
                "put",
                f"/api/v1/apps/{app_id}/space",
                json_body={"spaceId": targets["recycle_bin_space_id"]},
            )
            rec.add(
                "move another user's app to the Recycle Bin (fixture)",
                "put",
                f"/api/v1/apps/{app_id}/space",
                status,
                outcome,
                note,
                restricted=True,
            )

    s_app = targets.get("app_visible_to_both")
    if s_app:
        for suffix in ("", "/scripts"):
            path = f"/api/v1/apps/{s_app['id']}{suffix}"
            status, outcome, note = await probe(client, "get", path)
            rec.add(
                f"app visible to both accounts{suffix or ''} ({s_app['name']})",
                "get",
                path,
                status,
                outcome,
                note,
            )

    return findings


async def manage_fixture(client: QlikClient, action: str) -> int:
    """Create or remove the throwaway app used by the mutation rows.

    Run as the admin. The mutation probes need a target whose accidental
    modification costs nothing, which no real app qualifies as.
    """
    targets = json.loads(TARGETS_PATH.read_text(encoding="utf-8")) if TARGETS_PATH.exists() else {}

    if action == "create":
        created = await client.post(
            "/api/v1/apps",
            json_body={"attributes": {"name": "permission-check-fixture"}},
        )
        attrs = (created.json or {}).get("attributes") or {}
        app_id = attrs.get("id")
        if not app_id:
            print(f"could not create the fixture app: {created.status}")
            return 1
        targets["fixture_app"] = {"id": app_id, "name": attrs.get("name")}

        bins = await client.get("/api/v1/spaces", params={"name": "Recycle Bin"})
        match = [s for s in bins.data if s.get("name") == "Recycle Bin"]
        if match:
            targets["recycle_bin_space_id"] = match[0]["id"]
            print(f"Recycle Bin space: {match[0]['id']}")
        else:
            print("no Recycle Bin space visible; the move row will be skipped")

        TARGETS_PATH.write_text(json.dumps(targets, indent=2), encoding="utf-8")
        print(f"created fixture app {app_id} (owned by the admin, in their personal space)")
        return 0

    fixture = targets.get("fixture_app")
    if not fixture:
        print("no fixture recorded; nothing to remove")
        return 0
    try:
        await client.delete(f"/api/v1/apps/{fixture['id']}")
        print(f"deleted fixture app {fixture['id']}")
    except QlikError as exc:
        print(f"could not delete the fixture app {fixture['id']}: {exc}")
        return 1
    targets.pop("fixture_app", None)
    TARGETS_PATH.write_text(json.dumps(targets, indent=2), encoding="utf-8")
    return 0


async def run(args: argparse.Namespace) -> int:
    load_dotenv()
    configure_logging("WARNING")
    config = Config.from_env()
    store = SessionStore()
    session = UserSessionProvider(config, store)
    client = QlikClient(config, session)
    session.attach_transport(client)

    print(f"tenant: {config.tenant_url}\nclient: {config.client_id}\nstorage: {store.backend}\n")

    if args.as_user:
        record = store.load(config.tenant_url, config.client_id, args.as_user)
        if record is None:
            stored = store.list_sessions(config.tenant_url, config.client_id)
            print(f"no stored session for {args.as_user}")
            for entry in stored:
                print(f"  stored: {entry['user_name']}")
            return 1
        store.save(record, make_active=True)
        print(f"using the stored session for {record.user_name} (no browser)\n")

    try:
        if args.login or args.switch_account:
            print(f"signing in for the {args.role} column -- choose the right account")
            result = await session.login(force=True, prompt_login=args.switch_account)
            print(f"  {result['status']} as {result['user_name']}\n")

        targets = None
        if args.targets:
            if not TARGETS_PATH.exists():
                print(f"no {TARGETS_PATH}; run `plan` after recording both columns")
                return 1
            targets = json.loads(TARGETS_PATH.read_text(encoding="utf-8"))
            print(f"probing the shared targets from {TARGETS_PATH.name}\n")

        if args.fixture:
            return await manage_fixture(client, args.fixture)

        rec = Recorder()
        print(f"--- {args.role} column ---")
        findings = await run_probes(client, rec, args.role, targets)
    except QlikError as exc:
        print(f"\nFAILED: {exc}")
        return 1
    finally:
        await client.aclose()

    if findings.get("wrong_account"):
        print(
            f"\nABORTED: wrong account for the {args.role} column, nothing recorded.\n"
            "Re-run with --switch-account so Qlik asks which account to use."
        )
        return 1

    findings["rows"] = rec.rows
    findings["role"] = args.role
    findings["targeted"] = bool(targets)
    OUT_DIR.mkdir(mode=0o700, exist_ok=True)
    out = OUT_DIR / f"{args.role}.json"
    out.write_text(json.dumps(findings, indent=2), encoding="utf-8")
    print(f"\nwrote {out.relative_to(Path.cwd())}")

    if args.role == "consumer":
        offenders = [r for r in rec.rows if r["restricted"] and r["outcome"] == "allowed"]
        if offenders:
            print("\nRELEASE BLOCKER -- the consumer succeeded at a restricted operation:")
            for row in offenders:
                print(f"  - {row['label']} ({row['request']})")
            return 1
        print("\nno consumer-side success on any restricted row")
    return 0


def plan() -> int:
    """Pick ids that make the two columns comparable."""
    admin_path, consumer_path = OUT_DIR / "admin.json", OUT_DIR / "consumer.json"
    if not (admin_path.exists() and consumer_path.exists()):
        print("record both columns first")
        return 1
    admin = json.loads(admin_path.read_text(encoding="utf-8"))
    consumer = json.loads(consumer_path.read_text(encoding="utf-8"))

    consumer_spaces = {s["id"] for s in consumer["spaces"]}
    consumer_apps = {a["id"] for a in consumer["apps"]}
    targets: dict = {}

    # An app the admin can see that sits in a space the consumer has no access to.
    for app in admin["apps"]:
        if app["id"] not in consumer_apps and app.get("space_id") not in consumer_spaces:
            targets["app_outside_consumer_spaces"] = app
            break

    # An app both accounts can list, so the script row is a like-for-like compare.
    admin_apps = {a["id"]: a for a in admin["apps"]}
    for app_id in consumer_apps:
        if app_id in admin_apps:
            targets["app_visible_to_both"] = admin_apps[app_id]
            break

    OUT_DIR.mkdir(mode=0o700, exist_ok=True)
    TARGETS_PATH.write_text(json.dumps(targets, indent=2), encoding="utf-8")
    print(f"wrote {TARGETS_PATH.name}")
    for key, app in targets.items():
        print(f"  {key}: {app['name']} ({app['id']}) in space {app.get('space_id')}")
    missing = {"app_outside_consumer_spaces", "app_visible_to_both"} - set(targets)
    for key in sorted(missing):
        print(f"  {key}: NOT FOUND -- that row cannot be tested on this tenant")
    print(
        f"\nnext: permission_check.py consumer --as {consumer['identity']['user_id']} --targets"
        f"\n      permission_check.py admin    --as {admin['identity']['user_id']} --targets"
    )
    return 0


def compare() -> int:
    admin_path, consumer_path = OUT_DIR / "admin.json", OUT_DIR / "consumer.json"
    if not (admin_path.exists() and consumer_path.exists()):
        print("need both columns")
        return 1
    admin = json.loads(admin_path.read_text(encoding="utf-8"))
    consumer = json.loads(consumer_path.read_text(encoding="utf-8"))

    def cell(row: dict | None) -> str:
        if not row:
            return "not run"
        return f"{row['outcome']}" + (f" ({row['status']})" if row["status"] else "")

    print("## specs/080 section 13 -- two-account permission check\n")
    print(f"- consumer: {consumer['identity']['name']} — {', '.join(consumer['identity']['roles'])}")
    print(f"- admin: {admin['identity']['name']} — TenantAdmin (+{len(admin['identity']['roles']) - 1} more)")
    print(f"- targeted rows included: consumer={consumer.get('targeted')}, admin={admin.get('targeted')}\n")
    print("| Check | Restricted | As consumer | As admin |")
    print("|---|---|---|---|")

    admin_rows = {r["label"]: r for r in admin["rows"]}
    blockers = []
    for row in consumer["rows"]:
        mark = "yes" if row["restricted"] else "no"
        print(f"| {row['label']} | {mark} | {cell(row)} | {cell(admin_rows.get(row['label']))} |")
        if row["restricted"] and row["outcome"] == "allowed":
            blockers.append(row)

    print(
        f"\nVisibility: consumer sees {len(consumer['spaces'])} spaces / {len(consumer['apps'])} apps; "
        f"admin sees {len(admin['spaces'])} spaces / {len(admin['apps'])} apps."
    )
    if blockers:
        print(f"\n{len(blockers)} RELEASE BLOCKER(S):")
        for row in blockers:
            print(f"  - {row['label']} ({row['request']})")
        return 1
    print("\nPASS: the consumer succeeded at no restricted operation.")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["consumer", "admin", "plan", "compare"])
    parser.add_argument("--login", action="store_true", help="force a fresh browser sign-in")
    parser.add_argument(
        "--switch-account",
        action="store_true",
        help="sign in and make Qlik re-authenticate instead of reusing the browser session",
    )
    parser.add_argument("--as", dest="as_user", help="activate a stored session by user id")
    parser.add_argument(
        "--targets", action="store_true", help="also probe the shared ids chosen by `plan`"
    )
    parser.add_argument(
        "--fixture",
        choices=["create", "remove"],
        help="admin only: manage the throwaway app used by the mutation rows",
    )
    args = parser.parse_args(argv)

    if args.role == "plan":
        return plan()
    if args.role == "compare":
        return compare()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
