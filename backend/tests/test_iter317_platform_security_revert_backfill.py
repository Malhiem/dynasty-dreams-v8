"""Platform admin: security document and audit history, the PDF export, trade revert and ownership backfill."""
from pathlib import Path

import requests
from bson import ObjectId

from http_test_auth import test_admin_headers as admin_headers
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

BASE = f"{API_URL}/api/admin/platform"
SECURITY_DOC = Path(__file__).resolve().parents[2] / "SECURITY.md"  # where routes/admin_platform.py looks for it


def _call(method, path, headers=None, **kwargs):
    return getattr(requests, method)(f"{BASE}{path}", headers=headers or {}, timeout=120, **kwargs)


def test_the_security_pages_are_admin_only(security_users):
    user = security_users()["headers"]
    for method, path in (("get", "/security-doc"), ("get", "/security-audits"), ("get", "/security-export.pdf"),
                         ("post", f"/trades/{ObjectId()}/revert"), ("post", "/backfill-ownership"), ("post", f"/backfill-ownership/{ObjectId()}")):
        assert _call(method, path).status_code == 401, path
        assert _call(method, path, user).status_code == 403, path


def test_the_api_image_puts_the_security_doc_where_the_route_reads_it():
    """The route reads <parent of the app dir>/SECURITY.md; the image must copy the document there (the Security tab 404'd otherwise)."""
    import re
    dockerfile = (Path(__file__).resolve().parents[2] / "backend" / "Dockerfile").read_text()
    workdir = re.search(r"^WORKDIR\s+(\S+)", dockerfile, re.M).group(1)
    route_file = Path(workdir) / "routes" / "admin_platform.py"  # backend/ is copied into WORKDIR
    expected = route_file.parents[2] / "SECURITY.md"
    copies = re.findall(r"^COPY\s+SECURITY\.md\s+(\S+)", dockerfile, re.M)
    assert copies == [str(expected)], f"Dockerfile copies SECURITY.md to {copies}, route reads {expected}"


def test_the_security_doc_is_served_with_the_last_export_summary(security_db):
    admin = admin_headers()
    security_db.security_exports.insert_one({"sha256": "ab" * 32, "bytes": 123, "generated_at": "2099-01-01T00:00:00+00:00",
                                             "generated_by": "x@y.z", "filename": "export.pdf"})
    try:
        response = _call("get", "/security-doc", admin)
        if not SECURITY_DOC.exists():
            # The backend image copies only backend/, so the document is not on disk there.
            assert response.status_code == 404 and "SECURITY.md not found" in response.text
            return
        body = response.json()
        assert body["content"].lstrip().startswith("#") and body["bytes"] > 100 and body["modified_at"]
        assert body["last_export"]["sha256"] == "ab" * 32 and body["last_export"]["filename"] == "export.pdf"
    finally:
        security_db.security_exports.delete_many({"generated_at": "2099-01-01T00:00:00+00:00"})


def test_the_audit_history_is_seeded_and_totals_findings_by_status():
    body = _call("get", "/security-audits", admin_headers()).json()
    assert body["audits"] and all("_id" not in a for a in body["audits"])
    counted = {"open": 0, "in_progress": 0, "fixed": 0}
    for audit in body["audits"]:
        for finding in audit.get("findings") or []:
            status = (finding.get("status") or "open").lower()
            if status in counted:
                counted[status] += 1
    assert body["totals"] == counted
    dates = [a.get("audited_at") or "" for a in body["audits"]]
    assert dates == sorted(dates, reverse=True)


def test_the_security_export_is_a_real_pdf_download():
    response = _call("get", "/security-export.pdf", admin_headers())
    assert response.status_code == 200, response.text[:200]
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.content.startswith(b"%PDF") and len(response.content) > 1000
    assert "attachment" in response.headers.get("content-disposition", "").lower()


def _executed_trade(db, private_team, picks=False):
    league_id = private_team["league_id"]
    proposer_id = private_team["id"]
    target = db.teams.insert_one({"league_id": league_id, "name": "Other side", "owner_id": None, "roster": []}).inserted_id
    offered, requested = str(ObjectId()), str(ObjectId())
    # after the trade: the proposer holds what it asked for, the target holds what it was offered
    db.teams.update_one({"_id": ObjectId(proposer_id)}, {"$set": {"roster": [requested, "keeper"]}})
    db.teams.update_one({"_id": target}, {"$set": {"roster": [offered]}})
    assets_offered = [{"asset_type": "player", "player_id": offered}]
    assets_requested = [{"asset_type": "player", "player_id": requested}]
    pick_id = None
    if picks:
        pick_id = db.draft_picks.insert_one({"league_id": league_id, "year": 2030, "round": 2, "current_team_id": str(target),
                                             "original_team_id": proposer_id}).inserted_id
        assets_offered.append({"asset_type": "pick", "pick_id": str(pick_id)})
    trade = db.trades.insert_one({"league_id": league_id, "status": "executed", "proposer_team_id": proposer_id,
                                  "target_team_id": str(target), "assets_offered": assets_offered, "assets_requested": assets_requested}).inserted_id
    return {"trade": trade, "target": target, "offered": offered, "requested": requested, "pick": pick_id}


def test_reverting_an_executed_trade_returns_players_and_picks_and_records_it(private_team, security_db):
    ctx = _executed_trade(security_db, private_team, picks=True)
    league_id, proposer_id = private_team["league_id"], private_team["id"]
    admin = admin_headers()
    try:
        response = _call("post", f"/trades/{ctx['trade']}/revert", admin)
        assert response.status_code == 200, response.text
        assert response.json()["ok"] and response.json()["reverted_by"]
        proposer = security_db.teams.find_one({"_id": ObjectId(proposer_id)})["roster"]
        target = security_db.teams.find_one({"_id": ctx["target"]})["roster"]
        assert ctx["offered"] in proposer and ctx["requested"] not in proposer and "keeper" in proposer
        assert ctx["requested"] in target and ctx["offered"] not in target
        assert security_db.draft_picks.find_one({"_id": ctx["pick"]})["current_team_id"] == proposer_id
        trade = security_db.trades.find_one({"_id": ctx["trade"]})
        assert trade["status"] == "reverted" and trade["reverted_by_email"] and trade["reverted_at"]
        assert security_db.activity_feed.find_one({"league_id": league_id, "event_type": "platform_admin_trade_revert"})
        # the team owner is told (the other team has no owner in this fixture)
        notice = security_db.notifications.find_one({"user_id": private_team["owner"]["id"], "type": "trade_reverted"})
        assert notice and notice["league_id"] == league_id and "reverted" in notice["message"]
        assert security_db.notifications.count_documents({"type": "trade_reverted", "reason.trade_id": str(ctx["trade"])}) == 1
        # a second revert is refused and changes nothing
        again = _call("post", f"/trades/{ctx['trade']}/revert", admin)
        assert again.status_code == 400 and "terminal state" in again.text
    finally:
        security_db.trades.delete_one({"_id": ctx["trade"]})
        security_db.teams.delete_one({"_id": ctx["target"]})
        security_db.draft_picks.delete_many({"league_id": league_id})
        security_db.activity_feed.delete_many({"league_id": league_id, "event_type": "platform_admin_trade_revert"})
        security_db.notifications.delete_many({"type": "trade_reverted", "league_id": league_id})


def test_only_executed_trades_with_both_teams_present_can_be_reverted(private_team, security_db):
    admin = admin_headers()
    league_id = private_team["league_id"]
    pending = security_db.trades.insert_one({"league_id": league_id, "status": "pending", "proposer_team_id": private_team["id"], "target_team_id": private_team["id"]}).inserted_id
    missing = security_db.trades.insert_one({"league_id": league_id, "status": "executed", "proposer_team_id": private_team["id"],
                                             "target_team_id": str(ObjectId())}).inserted_id
    try:
        assert _call("post", "/trades/not-an-id/revert", admin).status_code == 400
        assert _call("post", f"/trades/{ObjectId()}/revert", admin).status_code == 404
        refused = _call("post", f"/trades/{pending}/revert", admin)
        assert refused.status_code == 400 and "Only executed" in refused.text
        assert _call("post", f"/trades/{missing}/revert", admin).status_code == 404
        assert security_db.trades.find_one({"_id": missing})["status"] == "executed"
    finally:
        security_db.trades.delete_many({"_id": {"$in": [pending, missing]}})


def test_ownership_backfill_runs_for_one_league_and_for_all(private_team):
    admin = admin_headers()
    one = _call("post", f"/backfill-ownership/{private_team['league_id']}", admin)
    assert one.status_code == 200, one.text
    assert isinstance(one.json(), dict)
    everything = _call("post", "/backfill-ownership", admin)
    assert everything.status_code == 200, everything.text
    assert everything.json()["leagues_processed"] == len(everything.json()["results"]) >= 1
