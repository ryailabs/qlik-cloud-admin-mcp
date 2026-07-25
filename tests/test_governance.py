"""The Recycle Bin rules, and that they now run with the user's own rights.

Success and blocked messages are asserted byte-for-byte against v0.2.0 wording: the
migration was supposed to change the transport, not what an admin reads.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from mcp.server.fastmcp import FastMCP

from qlik_admin_mcp.auth.session import UserSessionProvider
from qlik_admin_mcp.auth.storage import SessionStore
from qlik_admin_mcp.client import QlikClient
from qlik_admin_mcp.tools import register_tools
from qlik_admin_mcp.tools.governance import detect_recycle_bin_resource
from tests.conftest import TENANT

RECYCLE_BIN = [{"id": "RB1", "name": "Recycle Bin"}]


def app_in_space(space_id: str | None) -> httpx.Response:
    """An app record, used by the "already retired?" check before any move."""
    return httpx.Response(200, json={"attributes": {"id": "APP1", "spaceId": space_id}})


@pytest.fixture
async def tools(config, auth, tmp_path):
    api = QlikClient(config, auth)
    store = SessionStore(directory=tmp_path / "s", use_keyring=False)
    mcp = FastMCP("test")
    register_tools(
        mcp,
        client=api,
        session=UserSessionProvider(config, store, api),
        config_error=None,
    )

    async def call(name, **args) -> str:
        return str(await mcp.call_tool(name, args))

    try:
        yield call
    finally:
        await api.aclose()


@pytest.mark.parametrize(
    "path,expected",
    [
        ("v1/apps/APP1", ("app", "APP1")),
        ("/api/v1/apps/APP1", ("app", "APP1")),
        ("api/v1/apps/APP1", ("app", "APP1")),
        ("/v1/apps/APP1", ("app", "APP1")),
        ("v1/automations/AU1", ("automation", "AU1")),
        ("/api/v1/automations/AU1", ("automation", "AU1")),
        ("v1/data-files/DF1", ("datafile", "DF1")),
        ("/api/v1/data-files/DF1", ("datafile", "DF1")),
        ("v1/apps", (None, None)),
        ("v1/apps/", (None, None)),
        ("v1/reloads/R1", (None, None)),
    ],
)
def test_resource_detection_is_path_form_agnostic(path, expected):
    assert detect_recycle_bin_resource(path) == expected


async def test_space_deletion_is_blocked_with_the_original_wording(tools):
    for path in ("/api/v1/spaces/S1", "v1/spaces/S1"):
        message = await tools("qlikcloud_delete", path=path)
        assert (
            "Blocked: space deletion is not permitted through this tool. "
            "Spaces must be deleted manually in the Qlik Cloud Management Console."
        ) in message


async def test_unsupported_resource_is_blocked_with_the_original_wording(tools):
    message = await tools("qlikcloud_delete", path="/api/v1/reloads/R1")
    assert (
        "Blocked: this resource type is not supported by this tool. "
        "Supported: apps (recycle bin), automations, and data files."
    ) in message


async def test_app_is_moved_and_message_matches_v020(tools):
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(
            return_value=httpx.Response(200, json={"data": [{"name": "Sales App"}]})
        )
        mock.get("/api/v1/spaces").mock(
            return_value=httpx.Response(
                200,
                json={"data": RECYCLE_BIN + [{"id": "X", "name": "Recycle Bin Archive"}]},
            )
        )
        mock.get("/api/v1/apps/APP1").mock(return_value=app_in_space("PERSONAL"))
        put = mock.put("/api/v1/apps/APP1/space").mock(return_value=httpx.Response(200, json={}))
        message = await tools("qlikcloud_delete", path="/api/v1/apps/APP1")

    assert (
        "'Sales App' (APP1) has been moved to 'Recycle Bin'. "
        "It is no longer visible to end users but has not been hard-deleted."
    ) in message
    # Exact name match: the fuzzy extra result must be ignored.
    assert json.loads(put.calls[0].request.content) == {"spaceId": "RB1"}


async def test_name_lookup_failure_falls_back_to_the_id(tools):
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(500))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        mock.get("/api/v1/apps/APP1").mock(return_value=app_in_space(None))
        mock.put("/api/v1/apps/APP1/space").mock(return_value=httpx.Response(200, json={}))
        message = await tools("qlikcloud_delete", path="/api/v1/apps/APP1")

    assert "'APP1' (APP1) has been moved" in message


async def test_automation_uses_the_change_space_action(tools):
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        post = mock.post("/api/v1/automations/AU1/actions/change-space").mock(
            return_value=httpx.Response(200, json={})
        )
        message = await tools("qlikcloud_delete", path="/api/v1/automations/AU1")

    assert "has been moved to 'Recycle Bin'" in message
    assert json.loads(post.calls[0].request.content) == {"spaceId": "RB1"}


async def test_datafile_uses_the_bulk_change_space_shape(tools):
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        post = mock.post("/api/v1/data-files/actions/change-space").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "DF1", "status": 200}]})
        )
        message = await tools("qlikcloud_delete", path="/api/v1/data-files/DF1")

    assert "has been moved to 'Recycle Bin'" in message
    assert json.loads(post.calls[0].request.content) == {
        "change-space": [{"id": "DF1", "spaceId": "RB1"}]
    }


async def test_207_multi_status_item_failure_is_an_error(tools):
    """The outer response is 200 even when the item failed."""
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        mock.post("/api/v1/data-files/actions/change-space").mock(
            return_value=httpx.Response(
                200,
                json={"data": [{"id": "DF1", "status": 403, "detail": "no access to the file"}]},
            )
        )
        message = await tools("qlikcloud_delete", path="/api/v1/data-files/DF1")

    assert "Error 403" in message
    assert "no access to the file" in message
    assert "has been moved" not in message


async def test_invisible_recycle_bin_moves_nothing(tools):
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": []}))
        moved = mock.put("/api/v1/apps/APP1/space").mock(return_value=httpx.Response(200))
        message = await tools("qlikcloud_delete", path="/api/v1/apps/APP1")

    assert "Recycle bin unavailable" in message
    assert "Nothing was moved or deleted" in message
    assert moved.call_count == 0


async def test_an_app_already_in_the_recycle_bin_is_refused(tools):
    """Nothing already retired may be touched again, by anyone.

    Emptying the Recycle Bin happens in the Qlik Cloud Activity Center, never here.
    """
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(
            return_value=httpx.Response(200, json={"data": [{"name": "Retired App"}]})
        )
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        mock.get("/api/v1/apps/APP1").mock(return_value=app_in_space("RB1"))
        put = mock.put("/api/v1/apps/APP1/space").mock(return_value=httpx.Response(200, json={}))
        delete = mock.delete("/api/v1/apps/APP1").mock(return_value=httpx.Response(204))
        message = await tools("qlikcloud_delete", path="/api/v1/apps/APP1")

    assert "already in 'Recycle Bin'" in message
    assert "Activity Center" in message
    # The refusal is not an admin-overridable one.
    assert "not by tenant admins either" in message
    # Nothing was moved and nothing was deleted.
    assert put.call_count == 0
    assert delete.call_count == 0


async def test_a_retired_automation_is_refused_too(tools):
    """Automations and data files are checked via items, which carries spaceId."""
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(
            return_value=httpx.Response(
                200, json={"data": [{"name": "Retired Flow", "spaceId": "RB1"}]}
            )
        )
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        action = mock.post("/api/v1/automations/AU1/actions/change-space").mock(
            return_value=httpx.Response(200, json={})
        )
        message = await tools("qlikcloud_delete", path="/api/v1/automations/AU1")

    assert "already in 'Recycle Bin'" in message
    assert action.call_count == 0


async def test_a_failed_membership_check_does_not_block_a_legitimate_retire(tools):
    """A broken probe must not refuse a real retire; the move is idempotent anyway."""
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        mock.get("/api/v1/apps/APP1").mock(return_value=httpx.Response(500))
        put = mock.put("/api/v1/apps/APP1/space").mock(return_value=httpx.Response(200, json={}))
        message = await tools("qlikcloud_delete", path="/api/v1/apps/APP1")

    assert "has been moved to 'Recycle Bin'" in message
    assert put.call_count == 1


def test_no_tool_can_issue_a_raw_delete():
    """The only DELETE this server can make is the governed move, which is a PUT/POST.

    If a raw DELETE passthrough is ever added, this fails and the reviewer has to
    justify it against specs/005.
    """
    import inspect

    from qlik_admin_mcp.tools import assistants, data_products, governance, rest, session

    offenders = []
    for module in (assistants, data_products, governance, rest, session):
        source = inspect.getsource(module)
        if "client.delete(" in source or '"DELETE"' in source:
            offenders.append(module.__name__)
    assert offenders == [], offenders


async def test_403_on_the_move_is_a_permission_result_and_nothing_else_happens(tools):
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.get("/api/v1/items").mock(return_value=httpx.Response(200, json={"data": []}))
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": RECYCLE_BIN}))
        mock.get("/api/v1/apps/APP1").mock(return_value=app_in_space("SHARED1"))
        mock.put("/api/v1/apps/APP1/space").mock(
            return_value=httpx.Response(
                403, json={"errors": [{"title": "Forbidden", "detail": "not the owner"}]}
            )
        )
        delete = mock.delete("/api/v1/apps/APP1").mock(return_value=httpx.Response(204))
        message = await tools("qlikcloud_delete", path="/api/v1/apps/APP1")

    assert "cannot elevate" in message
    # Never fall back to a hard delete when the governed move is refused.
    assert delete.call_count == 0
