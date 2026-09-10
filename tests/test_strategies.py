"""Strategy folders: theses filed inside a saved command, resolved live.

The Current Strategies tab treats a saved command as a folder. These tests
cover the containment API: filing, the live join back to the thesis table,
duplicate and cross-kind refusals, detaching, and the folder's contents
going with the folder.
"""
from __future__ import annotations


def _make_strategy(auth_client, name: str):
    created = auth_client.post("/api/user/saved", json={
        "name": name,
        "command_path": "/thesis/quantitative_momentum",
        "parameters": {"index": "sp900"},
    })
    assert created.status_code == 201
    return created.json()


def _make_thesis(auth_client, title: str, symbols: str = "WDC"):
    created = auth_client.post("/api/theses", json={
        "title": title,
        "claim": "{} keeps its momentum because estimates are still rising.".format(symbols),
        "symbols": symbols,
    })
    assert created.status_code == 201
    return created.json()


def test_a_strategy_files_theses_and_resolves_them_live(auth_client):
    strategy = _make_strategy(auth_client, "QM folder")
    thesis = _make_thesis(auth_client, "WDC momentum", "WDC")

    filed = auth_client.post(
        "/api/user/saved/{}/items".format(strategy["id"]),
        json={"kind": "thesis", "ref_id": thesis["id"]},
    )
    assert filed.status_code == 201
    assert filed.json()["title"] == "WDC momentum"

    items = auth_client.get(
        "/api/user/saved/{}/items".format(strategy["id"])).json()
    assert [item["ref_id"] for item in items] == [thesis["id"]]
    assert items[0]["status"] == "open"
    assert items[0]["reviewed"] is True  # hand-written theses start reviewed

    # The join is live: a rename shows in the folder without refiling —
    # the folder holds a reference, never a copy.
    auth_client.patch("/api/theses/{}".format(thesis["id"]),
                      json={"title": "WDC momentum — revised",
                            "status": "closed"})
    items = auth_client.get(
        "/api/user/saved/{}/items".format(strategy["id"])).json()
    assert items[0]["title"] == "WDC momentum — revised"
    assert items[0]["status"] == "closed"


def test_filing_is_guarded_like_a_folder_not_a_log(auth_client):
    strategy = _make_strategy(auth_client, "QM folder guards")
    thesis = _make_thesis(auth_client, "STX momentum", "STX")
    url = "/api/user/saved/{}/items".format(strategy["id"])

    assert auth_client.post(url, json={"ref_id": thesis["id"]}).status_code == 201
    # The same document cannot be filed in the same folder twice.
    assert auth_client.post(url, json={"ref_id": thesis["id"]}).status_code == 400
    # Only kinds the shelf knows are accepted.
    assert auth_client.post(url, json={
        "kind": "watchlist", "ref_id": 1}).status_code == 400
    # A thesis id that is not the caller's is indistinguishable from absent.
    assert auth_client.post(url, json={"ref_id": 999_999}).status_code == 404


def test_detaching_and_deleting_leave_the_theses_alone(auth_client):
    strategy = _make_strategy(auth_client, "QM folder teardown")
    thesis = _make_thesis(auth_client, "MU momentum", "MU")
    url = "/api/user/saved/{}/items".format(strategy["id"])
    item = auth_client.post(url, json={"ref_id": thesis["id"]}).json()

    assert auth_client.delete(
        "{}/{}".format(url, item["id"])).status_code == 204
    assert auth_client.get(url).json() == []

    # Refile, then delete the whole strategy: the folder and its filing rows
    # go, the thesis stays.
    auth_client.post(url, json={"ref_id": thesis["id"]})
    assert auth_client.delete(
        "/api/user/saved/{}".format(strategy["id"])).status_code == 204
    still_there = auth_client.get("/api/theses/{}".format(thesis["id"]))
    assert still_there.status_code == 200
