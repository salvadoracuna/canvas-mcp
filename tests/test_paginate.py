"""Tests for _paginate — must survive Canvas's broken pagination cursors.

Some Canvas endpoints (e.g. course files) emit a 'next' link that points back
to a page already fetched, which would loop forever. _paginate must terminate
and must not return duplicated items.
"""
import asyncio

import httpx

from main import _paginate


def _run(handler, **kwargs):
    async def go():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            # wait_for guarantees the test fails (not hangs) if pagination loops
            return await asyncio.wait_for(
                _paginate(client, "https://canvas.test/api/v1/items", **kwargs),
                timeout=5,
            )

    return asyncio.run(go())


def test_terminates_on_self_referential_next():
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        if page is None or page == "1":
            items = [{"id": 1}, {"id": 2}]
            link = '<https://canvas.test/api/v1/items?page=2>; rel="next"'
        else:
            # Canvas bug: page 2's "next" points to page 2 again
            items = [{"id": 3}]
            link = '<https://canvas.test/api/v1/items?page=2>; rel="next"'
        return httpx.Response(200, json=items, headers={"Link": link})

    results = _run(handler)
    assert [r["id"] for r in results] == [1, 2, 3]


def test_deduplicates_repeated_items():
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        if page is None or page == "1":
            items = [{"id": 10}, {"id": 11}]
            link = '<https://canvas.test/api/v1/items?page=2>; rel="next"'
        else:
            # overlaps with page 1 (id 11), then self-references
            items = [{"id": 11}, {"id": 12}]
            link = '<https://canvas.test/api/v1/items?page=2>; rel="next"'
        return httpx.Response(200, json=items, headers={"Link": link})

    results = _run(handler)
    assert [r["id"] for r in results] == [10, 11, 12]


def test_normal_multipage_still_works():
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        if page is None or page == "1":
            return httpx.Response(
                200, json=[{"id": 1}],
                headers={"Link": '<https://canvas.test/api/v1/items?page=2>; rel="next"'},
            )
        return httpx.Response(200, json=[{"id": 2}])  # no next → ends

    results = _run(handler)
    assert [r["id"] for r in results] == [1, 2]
