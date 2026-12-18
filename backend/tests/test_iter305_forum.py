"""League forum: who can read and post, what threads and replies record, and who may delete them."""
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from tests.http_test_auth import test_admin_headers as admin_headers


def _join(db, league_id, user, name="Forum member team"):
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"is_private": False}})
    try:
        response = requests.post(f"{API_URL}/api/teams", json={"name": name, "league_id": league_id}, headers=user["headers"], timeout=20)
    finally:
        db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"is_private": True}})
    assert response.status_code == 200, response.text


@pytest.fixture
def forum(private_team, security_db, security_users):
    db, lid = security_db, private_team["league_id"]
    member, stranger = security_users(), security_users()
    _join(db, lid, member)
    try:
        yield {"db": db, "league_id": lid, "commissioner": private_team["owner"], "member": member, "stranger": stranger}
    finally:
        db.forum_threads.delete_many({"league_id": lid})
        db.forum_posts.delete_many({"league_id": lid})
        db.teams.delete_many({"league_id": lid})


def _req(method, path, headers=None, **kwargs):
    return requests.request(method, f"{API_URL}/api/forum{path}", headers=headers or {}, timeout=20, **kwargs)


def _new_thread(forum, who="member", title="Trade deadline", body="Thoughts?"):
    response = _req("POST", "/threads", forum[who]["headers"], json={"league_id": forum["league_id"], "title": title, "body": body})
    assert response.status_code == 200, response.text
    return response.json()["thread_id"]


def test_a_member_starts_a_thread_with_a_first_post(forum):
    thread_id = _new_thread(forum, title="  Trade deadline  ", body="  Thoughts?  ")
    thread = _req("GET", f"/threads/{thread_id}", forum["member"]["headers"]).json()
    assert thread["title"] == "Trade deadline" and thread["post_count"] == 1
    assert thread["pinned"] is False and thread["locked"] is False and thread["author_email"] == forum["member"]["email"]
    posts = _req("GET", f"/threads/{thread_id}/posts", forum["member"]["headers"]).json()["posts"]
    assert [p["body"] for p in posts] == ["Thoughts?"]


@pytest.mark.parametrize("body", [{"title": "t", "body": "b"}, {"league_id": "L", "body": "b"},
                                   {"league_id": "L", "title": "t"}, {"league_id": "L", "title": "t", "body": "  "},
                                   {"league_id": "L", "title": "x" * 201, "body": "b"}])
def test_a_thread_needs_a_league_title_and_body(forum, body):
    body = {k: (forum["league_id"] if v == "L" else v) for k, v in body.items()}
    assert _req("POST", "/threads", forum["member"]["headers"], json=body).status_code == 400


def test_only_members_read_and_write_threads(forum):
    thread_id = _new_thread(forum)
    lid = forum["league_id"]
    payload = {"league_id": lid, "title": "t", "body": "b"}
    assert _req("POST", "/threads", json=payload).status_code == 401
    assert _req("POST", "/threads", forum["stranger"]["headers"], json=payload).status_code == 403
    assert _req("GET", "/threads", forum["stranger"]["headers"], params={"league_id": lid}).status_code == 403
    assert _req("GET", f"/threads/{thread_id}", forum["stranger"]["headers"]).status_code == 403
    assert _req("GET", f"/threads/{thread_id}/posts", forum["stranger"]["headers"]).status_code == 403
    assert _req("POST", f"/threads/{thread_id}/posts", forum["stranger"]["headers"], json={"body": "hi"}).status_code == 403
    assert _req("GET", f"/threads/{thread_id}").status_code == 401
    # the commissioner and a platform admin are members too
    assert _req("GET", f"/threads/{thread_id}", forum["commissioner"]["headers"]).status_code == 200
    assert _req("GET", f"/threads/{thread_id}", admin_headers()).status_code == 200


def test_an_unknown_league_or_thread_is_a_404(forum):
    headers = forum["member"]["headers"]
    assert _req("POST", "/threads", headers, json={"league_id": "000000000000000000000001", "title": "t", "body": "b"}).status_code == 404
    assert _req("POST", "/threads", headers, json={"league_id": "not-an-id", "title": "t", "body": "b"}).status_code == 404
    for path in ("/threads/not-an-id", "/threads/000000000000000000000001", "/threads/000000000000000000000001/posts"):
        assert _req("GET", path, headers).status_code == 404
    assert _req("POST", "/threads/000000000000000000000001/posts", headers, json={"body": "x"}).status_code == 404
    assert _req("DELETE", "/threads/000000000000000000000001", headers).status_code == 404
    assert _req("DELETE", "/posts/000000000000000000000001", headers).status_code == 404
    assert _req("DELETE", "/posts/not-an-id", headers).status_code == 404


def test_the_thread_list_puts_pinned_threads_first_then_the_most_recent(forum):
    older, newer, pinned = (_new_thread(forum, title=t) for t in ("older", "newer", "pinned"))
    db = forum["db"]
    now = datetime.now(timezone.utc)
    for tid, age in ((older, 3), (newer, 1), (pinned, 9)):
        db.forum_threads.update_one({"_id": ObjectId(tid)}, {"$set": {"last_post_at": (now - timedelta(hours=age)).isoformat()}})
    db.forum_threads.update_one({"_id": ObjectId(pinned)}, {"$set": {"pinned": True}})
    headers = forum["member"]["headers"]
    listed = _req("GET", "/threads", headers, params={"league_id": forum["league_id"]}).json()
    assert listed["total"] == 3 and [t["title"] for t in listed["threads"]] == ["pinned", "newer", "older"]
    page = _req("GET", "/threads", headers, params={"league_id": forum["league_id"], "limit": 1, "skip": 1}).json()
    assert page["total"] == 3 and [t["title"] for t in page["threads"]] == ["newer"]
    assert _req("GET", "/threads", headers, params={"league_id": forum["league_id"], "limit": 0}).status_code == 422


def test_a_reply_bumps_the_thread(forum):
    thread_id = _new_thread(forum)
    reply = _req("POST", f"/threads/{thread_id}/posts", forum["commissioner"]["headers"], json={"body": "  I agree  "})
    assert reply.status_code == 200, reply.text
    thread = _req("GET", f"/threads/{thread_id}", forum["member"]["headers"]).json()
    assert thread["post_count"] == 2
    posts = _req("GET", f"/threads/{thread_id}/posts", forum["member"]["headers"], params={"limit": 1}).json()["posts"]
    assert len(posts) == 1
    assert _req("POST", f"/threads/{thread_id}/posts", forum["member"]["headers"], json={"body": "  "}).status_code == 400


def test_a_locked_thread_takes_no_replies(forum):
    thread_id = _new_thread(forum)
    forum["db"].forum_threads.update_one({"_id": ObjectId(thread_id)}, {"$set": {"locked": True}})
    assert _req("POST", f"/threads/{thread_id}/posts", forum["member"]["headers"], json={"body": "hi"}).status_code == 403
    assert _req("GET", f"/threads/{thread_id}", forum["member"]["headers"]).json()["locked"] is True


def test_a_muted_user_cannot_reply_until_the_mute_ends(forum):
    thread_id = _new_thread(forum)
    users, uid = forum["db"].users, ObjectId(forum["member"]["id"])
    reply = lambda: _req("POST", f"/threads/{thread_id}/posts", forum["member"]["headers"], json={"body": "hi"})  # noqa: E731
    users.update_one({"_id": uid}, {"$set": {"chat_muted_until": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}})
    assert reply().status_code == 403
    users.update_one({"_id": uid}, {"$set": {"chat_muted_until": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()}})
    assert reply().status_code == 200
    users.update_one({"_id": uid}, {"$set": {"chat_muted_until": "not a date"}})  # an unreadable mute is ignored
    assert reply().status_code == 200


def test_authors_and_admins_delete_posts_and_the_text_is_hidden(forum):
    thread_id = _new_thread(forum)
    reply = _req("POST", f"/threads/{thread_id}/posts", forum["commissioner"]["headers"], json={"body": "mine"}).json()["post_id"]
    assert _req("DELETE", f"/posts/{reply}", forum["member"]["headers"]).status_code == 403  # not the author
    assert _req("DELETE", f"/posts/{reply}").status_code == 401
    assert _req("DELETE", f"/posts/{reply}", forum["commissioner"]["headers"]).status_code == 200
    posts = _req("GET", f"/threads/{thread_id}/posts", forum["member"]["headers"]).json()["posts"]
    assert [p["body"] for p in posts] == ["Thoughts?", "[deleted by admin]"]
    row = forum["db"].forum_posts.find_one({"_id": ObjectId(reply)})
    assert row["deleted_at"] and row["deleted_by_admin"] is None
    first = forum["db"].forum_posts.find_one({"thread_id": thread_id})["_id"]
    assert _req("DELETE", f"/posts/{first}", admin_headers()).status_code == 200
    assert forum["db"].forum_posts.find_one({"_id": first})["deleted_by_admin"]


def test_a_thread_is_deleted_by_its_author_or_an_admin_with_its_posts(forum):
    mine, other = _new_thread(forum), _new_thread(forum, who="commissioner", title="theirs")
    assert _req("DELETE", f"/threads/{other}", forum["member"]["headers"]).status_code == 403
    assert _req("DELETE", f"/threads/{mine}").status_code == 401
    assert _req("DELETE", f"/threads/{mine}", forum["member"]["headers"]).status_code == 200
    assert forum["db"].forum_threads.find_one({"_id": ObjectId(mine)}) is None
    assert forum["db"].forum_posts.count_documents({"thread_id": mine}) == 0
    assert _req("DELETE", f"/threads/{other}", admin_headers()).status_code == 200
