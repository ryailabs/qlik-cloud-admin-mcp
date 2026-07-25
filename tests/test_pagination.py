"""Following links.next, merging pages, and reporting every cap."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from qlik_admin_mcp.client import MAX_TOTAL_ITEMS
from qlik_admin_mcp.errors import QlikApiError
from tests.conftest import TENANT


def page(items, next_cursor=None):
    body = {"data": items, "links": {"self": {"href": f"{TENANT}/api/v1/spaces"}}}
    if next_cursor:
        body["links"]["next"] = {"href": f"{TENANT}/api/v1/spaces?next={next_cursor}"}
    return httpx.Response(200, json=body)


async def test_three_pages_are_merged(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get(path="/api/v1/spaces").mock(
            side_effect=[
                page([{"id": 1}, {"id": 2}], "c1"),
                page([{"id": 3}, {"id": 4}], "c2"),
                page([{"id": 5}]),
            ]
        )
        merged = await client.get_all_pages("/api/v1/spaces")

    assert [item["id"] for item in merged["data"]] == [1, 2, 3, 4, 5]
    assert merged["pageCount"] == 3
    assert merged["itemCount"] == 5
    assert merged["truncated"] is False
    assert "links" not in merged  # a next href would be misleading once merged
    assert route.call_count == 3


async def test_max_pages_truncation_is_reported(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(
            side_effect=[page([{"id": 1}], "c1"), page([{"id": 2}], "c2"), page([{"id": 3}])]
        )
        merged = await client.get_all_pages("/api/v1/spaces", max_pages=2)

    assert merged["pageCount"] == 2
    assert merged["truncated"] is True
    assert "max_pages=2" in merged["truncatedReason"]


async def test_last_page_within_max_pages_is_not_flagged(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(
            side_effect=[page([{"id": 1}], "c1"), page([{"id": 2}])]
        )
        merged = await client.get_all_pages("/api/v1/spaces", max_pages=2)

    assert merged["truncated"] is False


async def test_payload_without_links_is_one_page(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(
            return_value=httpx.Response(200, json={"data": [{"id": 1}]})
        )
        merged = await client.get_all_pages("/api/v1/spaces")

    assert merged == {"data": [{"id": 1}], "pageCount": 1, "itemCount": 1, "truncated": False}


async def test_off_host_next_link_is_refused(client):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{TENANT}/api/v1/spaces").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [{"id": 1}],
                    "links": {"next": {"href": "https://evil.example.com/api/v1/spaces"}},
                },
            )
        )
        evil = mock.get("https://evil.example.com/api/v1/spaces").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "stolen"}]})
        )
        with pytest.raises(ValueError, match="refusing to follow"):
            await client.get_all_pages("/api/v1/spaces")

    assert evil.call_count == 0


async def test_failure_on_a_later_page_raises(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(
            side_effect=[page([{"id": 1}], "c1"), httpx.Response(403)]
        )
        with pytest.raises(QlikApiError):
            await client.get_all_pages("/api/v1/spaces")


async def test_item_cap_is_reported(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(
            return_value=page([{"id": n} for n in range(MAX_TOTAL_ITEMS + 10)], "more")
        )
        merged = await client.get_all_pages("/api/v1/spaces")

    assert merged["truncated"] is True
    assert "item limit" in merged["truncatedReason"]


async def test_character_cap_is_reported_and_output_bounded(client):
    with respx.mock(base_url=TENANT) as mock:
        fat = [{"id": n, "blob": "x" * 400} for n in range(600)]
        mock.get(path="/api/v1/spaces").mock(return_value=page(fat))
        merged = await client.get_all_pages("/api/v1/spaces")

    assert merged["truncated"] is True
    assert "characters" in merged["truncatedReason"]
    assert merged["itemCount"] < 600
    assert len(json.dumps(merged)) < 260_000


async def test_max_pages_ceiling_is_enforced(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(return_value=page([{"id": 1}]))
        merged = await client.get_all_pages("/api/v1/spaces", max_pages=10_000)

    assert merged["pageCount"] == 1  # ceiling applies without error


async def test_string_next_href_shape_is_followed(client):
    """Not every endpoint wraps next in an object."""
    with respx.mock(base_url=TENANT) as mock:
        mock.get(path="/api/v1/spaces").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "data": [{"id": 1}],
                        "links": {"next": f"{TENANT}/api/v1/spaces?next=c1"},
                    },
                ),
                page([{"id": 2}]),
            ]
        )
        merged = await client.get_all_pages("/api/v1/spaces")

    assert merged["itemCount"] == 2
