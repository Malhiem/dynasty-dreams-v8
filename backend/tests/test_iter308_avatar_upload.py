"""Avatar upload and removal: accepted types, size limits, resizing, and what is stored."""
import base64
import io

import pytest
import requests
from bson import ObjectId
from PIL import Image

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

URL = f"{API_URL}/api/users/me/avatar"


def _image(fmt, size=(800, 600), mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, format=fmt)
    return out.getvalue()


def _upload(user, data, content_type, name="a.img"):
    return requests.post(URL, files={"file": (name, data, content_type)}, headers=user["headers"], timeout=30)


def _stored(response):
    url = response.json()["avatar_url"]
    assert url.startswith("data:image/png;base64,")
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


@pytest.mark.parametrize("fmt,content_type", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp"), ("GIF", "image/gif")])
def test_each_accepted_type_is_shrunk_to_fit_256_square_and_stored_as_png(security_users, security_db, fmt, content_type):
    user = security_users()
    response = _upload(user, _image(fmt), content_type)
    assert response.status_code == 200, response.text
    image = _stored(response)
    assert image.format == "PNG" and image.size == (256, 192)  # 800x600 keeps its shape
    assert security_db.users.find_one({"_id": ObjectId(user["id"])})["avatar_url"] == response.json()["avatar_url"]
    assert security_db.users.find_one({"_id": ObjectId(user["id"])}).get("avatar_updated_at")


def test_a_small_image_is_not_enlarged_and_a_palette_image_is_converted(security_users):
    user = security_users()
    assert _stored(_upload(user, _image("PNG", (40, 30)), "image/png")).size == (40, 30)
    assert _stored(_upload(user, _image("PNG", (300, 300), "P"), "image/png")).size == (256, 256)


def test_the_wrong_type_an_empty_file_and_a_big_file_are_refused(security_users, security_db):
    user = security_users()
    assert _upload(user, b"<svg/>", "image/svg+xml").status_code == 400
    assert _upload(user, b"%PDF-1.4", "application/pdf").status_code == 400
    empty = _upload(user, b"", "image/png")
    assert empty.status_code == 400 and "Empty" in empty.text
    big = _upload(user, b"\x89PNG" + b"0" * (1024 * 1024 + 1), "image/png")
    assert big.status_code == 400 and "too large" in big.text
    assert not security_db.users.find_one({"_id": ObjectId(user["id"])}).get("avatar_url")


def test_a_file_that_claims_to_be_an_image_but_is_not_is_refused(security_users):
    response = _upload(security_users(), b"this is not a png", "image/png")
    assert response.status_code == 400 and "Could not process" in response.text


def test_the_upload_needs_a_login_and_a_file(security_users):
    assert requests.post(URL, files={"file": ("a.png", _image("PNG"), "image/png")}, timeout=20).status_code == 401
    assert requests.post(URL, headers=security_users()["headers"], timeout=20).status_code == 422


def test_removing_the_avatar_clears_it_and_is_safe_to_repeat(security_users, security_db):
    user = security_users()
    _upload(user, _image("PNG", (50, 50)), "image/png")
    for _ in range(2):
        response = requests.delete(URL, headers=user["headers"], timeout=20)
        assert response.status_code == 200 and response.json() == {"avatar_url": None}
    row = security_db.users.find_one({"_id": ObjectId(user["id"])})
    assert "avatar_url" not in row and "avatar_updated_at" not in row
    assert requests.delete(URL, timeout=20).status_code == 401
