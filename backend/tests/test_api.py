"""
End-to-end API tests. Run from the backend folder:

    python -m unittest discover -s tests -v

They use a throw-away SQLite database and media folder.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

TEMP = tempfile.mkdtemp(prefix="bloom-test-")
os.environ["BLOOM_DATA_DIR"] = TEMP
os.environ["BLOOM_SECRET_KEY"] = "test-secret-key-that-is-long-enough-123456"
os.environ["BLOOM_ENV"] = "testing"
os.environ["BLOOM_ALLOWED_ORIGINS"] = "http://localhost:5173,http://127.0.0.1:5173"
os.environ.pop("BLOOM_ENV_FILE", None)
os.environ.pop("DATABASE_URL", None)

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.main import app  # noqa: E402
from app.security import reset_login_rate  # noqa: E402

HEADERS = {"X-Bloom-Client": "1"}

import contextlib
import json
import socket
import threading
import time

import uvicorn
from websockets.sync.client import connect as _ws_connect


@contextlib.contextmanager
def live_server():
    """Runs the real app in uvicorn so WebSockets share one event loop, like production."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def ws_connect(url, client, origin="http://localhost:5173"):
    cookie = f"bloom_session={client.cookies.get('bloom_session')}"
    return _ws_connect(url, additional_headers={"Cookie": cookie}, origin=origin, open_timeout=5)


def recv(ws):
    return json.loads(ws.recv(timeout=5))


def send(ws, message):
    ws.send(json.dumps(message))



def png_bytes(color=(200, 80, 120), size=(64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def recipe(word="love"):
    return {"format": "bloom-flower", "version": 1, "word": word}


class BloomApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._ctx = TestClient(app)
        cls._ctx.__enter__()  # runs startup (migrations)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._ctx.__exit__(None, None, None)
        shutil.rmtree(TEMP, ignore_errors=True)

    def setUp(self) -> None:
        reset_login_rate()

    def client(self, username: str, name: str) -> tuple[TestClient, dict]:
        client = TestClient(app, headers=HEADERS)
        response = client.post(
            "/api/auth/register", json={"username": username, "display_name": name, "password": "petals-123"}
        )
        self.assertEqual(response.status_code, 201, response.text)
        return client, response.json()

    def upload(self, client: TestClient, kind="photo", color=(200, 80, 120)) -> dict:
        response = client.post("/api/media", files={"file": ("p.png", png_bytes(color), "image/png")}, data={"kind": kind})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    # ------------------------------------------------------------------

    def test_01_accounts(self) -> None:
        client, me = self.client("sindhu", "Sindhu")
        self.assertRegex(me["bloom_id"], r"^BLM-[A-Z0-9]{4}-[A-Z0-9]{4}$")
        self.assertEqual(client.get("/api/auth/me").json()["username"], "sindhu")
        # duplicate username
        dup = TestClient(app, headers=HEADERS).post(
            "/api/auth/register", json={"username": "Sindhu", "display_name": "x", "password": "petals-123"}
        )
        self.assertEqual(dup.status_code, 409)
        # wrong password, then right password
        anon = TestClient(app, headers=HEADERS)
        self.assertEqual(anon.post("/api/auth/login", json={"username": "sindhu", "password": "nope-nope"}).status_code, 401)
        self.assertEqual(anon.post("/api/auth/login", json={"username": "sindhu", "password": "petals-123"}).status_code, 200)
        self.assertEqual(anon.post("/api/auth/logout").status_code, 204)
        self.assertEqual(anon.get("/api/auth/me").status_code, 401)
        # CSRF header is required for changes
        bare = TestClient(app)
        self.assertEqual(bare.post("/api/auth/login", json={"username": "sindhu", "password": "petals-123"}).status_code, 403)
        # weak input is rejected
        self.assertEqual(
            anon.post("/api/auth/register", json={"username": "a", "display_name": "x", "password": "short"}).status_code, 422
        )

    def test_profile_fields_and_avatar_upload_persist(self) -> None:
        owner, _ = self.client("profile_owner", "Profile Owner")
        viewer, _ = self.client("profile_viewer", "Profile Viewer")
        media = self.upload(owner, kind="avatar")
        updated = owner.patch(
            "/api/auth/me",
            json={
                "display_name": "Bloom Friend",
                "bio": "Growing something lovely.",
                "favorite_word": "petals",
                "avatar_media_id": media["id"],
                "privacy": {"profile_visibility": "everyone"},
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        profile = updated.json()
        self.assertEqual(profile["bio"], "Growing something lovely.")
        self.assertEqual(profile["favorite_word"], "petals")
        self.assertEqual(profile["avatar_media_id"], media["id"])
        self.assertEqual(profile["avatar_url"], media["url"])
        self.assertEqual(viewer.get(media["url"]).status_code, 200)

        owner.patch("/api/auth/me", json={"privacy": {"profile_visibility": "friends"}})
        self.assertEqual(viewer.get(media["url"]).status_code, 404)
        request = owner.post("/api/friends/requests", json={"bloom_id": viewer.get("/api/auth/me").json()["bloom_id"]})
        self.assertEqual(request.status_code, 201, request.text)
        request_id = viewer.get("/api/friends").json()["incoming"][0]["request_id"]
        accepted = viewer.post(f"/api/friends/requests/{request_id}/accept")
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(viewer.get(media["url"]).status_code, 200)

        private = owner.patch("/api/auth/me", json={"privacy": {"profile_visibility": "private"}})
        self.assertEqual(private.status_code, 200, private.text)
        self.assertEqual(viewer.get(media["url"]).status_code, 404)
        self.assertEqual(owner.get(media["url"]).status_code, 200)

        flower = owner.patch(
            "/api/auth/me",
            json={"avatar_media_id": None, "avatar_recipe": recipe("solstice")},
        )
        self.assertEqual(flower.status_code, 200, flower.text)
        self.assertIsNone(flower.json()["avatar_media_id"])
        self.assertEqual(flower.json()["avatar_recipe"]["word"], "solstice")

        non_avatar = self.upload(owner, kind="photo")
        rejected = owner.patch("/api/auth/me", json={"avatar_media_id": non_avatar["id"]})
        self.assertEqual(rejected.status_code, 422)

    def test_02_designs_and_validation(self) -> None:
        client, _ = self.client("designer", "Designer")
        created = client.post("/api/designs", json={"title": "", "recipe": recipe("hello")})
        self.assertEqual(created.status_code, 201, created.text)
        design = created.json()
        self.assertEqual(design["title"], "hello")
        self.assertEqual(design["recipe"]["colors"]["ring1"], "#ffe6f2")  # original colours filled in
        bad = client.post("/api/designs", json={"recipe": {**recipe(), "petalSize": 9}})
        self.assertEqual(bad.status_code, 422)
        bad_color = client.post("/api/designs", json={"recipe": {**recipe(), "colors": {"ring1": "red"}}})
        self.assertEqual(bad_color.status_code, 422)
        updated = client.put(f"/api/designs/{design['id']}", json={"title": "Hi", "recipe": {**recipe("hi"), "rotation": 15}})
        self.assertEqual(updated.json()["recipe"]["rotation"], 15)
        self.assertEqual(len(client.get("/api/designs").json()), 1)
        other, _ = self.client("snoop", "Snoop")
        self.assertEqual(other.get(f"/api/designs/{design['id']}").status_code, 404)
        self.assertEqual(client.delete(f"/api/designs/{design['id']}").status_code, 204)

    def test_03_journal_albums_and_privacy(self) -> None:
        client, _ = self.client("journaler", "Journaler")
        stranger, _ = self.client("stranger", "Stranger")
        photo = self.upload(client)
        original = self.upload(client, kind="original")
        # not an image
        junk = client.post("/api/media", files={"file": ("x.png", b"hello", "image/png")})
        self.assertEqual(junk.status_code, 422)
        album = client.post("/api/albums", json={"name": "Summer"}).json()
        entry = client.post(
            "/api/journal",
            json={
                "entry_type": "photo",
                "title": "Garden day",
                "caption": "roses everywhere",
                "recipe": recipe("rose"),
                "photo_media_id": photo["id"],
                "original_media_id": original["id"],
                "edit_state": {"theme": {"name": "Polaroid"}},
                "album_ids": [album["id"]],
            },
        )
        self.assertEqual(entry.status_code, 201, entry.text)
        entry = entry.json()
        self.assertEqual(entry["album_ids"], [album["id"]])
        # private: strangers cannot see the photo or the entry
        self.assertEqual(client.get(entry["photo_url"]).status_code, 200)
        self.assertEqual(stranger.get(entry["photo_url"]).status_code, 404)
        self.assertEqual(stranger.get(f"/api/journal/{entry['id']}").status_code, 404)
        # strangers cannot attach someone else's media to their own entry
        steal = stranger.post("/api/journal", json={"entry_type": "photo", "photo_media_id": photo["id"]})
        self.assertEqual(steal.status_code, 404)
        # search and filters
        self.assertEqual(len(client.get("/api/journal", params={"q": "roses"}).json()), 1)
        self.assertEqual(len(client.get("/api/journal", params={"q": "polaroid"}).json()), 1)
        self.assertEqual(len(client.get("/api/journal", params={"q": "tulip"}).json()), 0)
        self.assertEqual(len(client.get("/api/journal", params={"album_id": album["id"]}).json()), 1)
        self.assertEqual(len(client.get("/api/journal", params={"type": "flower"}).json()), 0)
        # edit, duplicate, delete
        patched = client.patch(f"/api/journal/{entry['id']}", json={"title": "Garden", "album_ids": []}).json()
        self.assertEqual(patched["title"], "Garden")
        self.assertEqual(patched["album_ids"], [])
        copy = client.post(f"/api/journal/{entry['id']}/duplicate").json()
        self.assertEqual(copy["photo_media_id"], photo["id"])
        self.assertEqual(client.delete(f"/api/journal/{entry['id']}").status_code, 204)
        self.assertEqual(client.get(copy["photo_url"]).status_code, 200)  # still used by the copy
        # dropping the kept original deletes it once unused
        client.patch(f"/api/journal/{copy['id']}", json={"keep_original": False})
        self.assertEqual(client.get(f"/api/media/{original['id']}").status_code, 404)
        self.assertEqual(client.delete(f"/api/journal/{copy['id']}").status_code, 204)
        self.assertEqual(client.get(f"/api/media/{photo['id']}").status_code, 404)
        # flower entry needs a recipe
        self.assertEqual(client.post("/api/journal", json={"entry_type": "flower"}).status_code, 422)
        # album management
        self.assertEqual(client.post("/api/albums", json={"name": "Summer"}).status_code, 409)
        self.assertEqual(client.patch(f"/api/albums/{album['id']}", json={"name": "Spring"}).json()["name"], "Spring")
        self.assertEqual(stranger.delete(f"/api/albums/{album['id']}").status_code, 404)
        self.assertEqual(client.delete(f"/api/albums/{album['id']}").status_code, 204)

    def test_04_friends_projects_and_live(self) -> None:
        a, me_a = self.client("asha", "Asha")
        b, me_b = self.client("bindu", "Bindu")
        c, me_c = self.client("chitra", "Chitra")

        # lookup by Bloom ID (also accepts lowercase / no dashes)
        found = a.get("/api/users/lookup", params={"bloom_id": me_b["bloom_id"].lower().replace("-", "")})
        self.assertEqual(
            found.json(),
            {
                "bloom_id": me_b["bloom_id"],
                "display_name": "Bindu",
                "avatar_recipe": None,
                "avatar_url": None,
                "relation": "none",
            },
        )
        self.assertNotIn("username", found.json())
        # cannot invite non-friends to anything
        self.assertEqual(
            a.post("/api/projects", json={"title": "x", "mode": "twin", "invite_bloom_id": me_b["bloom_id"]}).status_code, 422
        )
        self.assertEqual(a.post("/api/live/rooms", json={"friend_bloom_id": me_b["bloom_id"]}).status_code, 422)

        request = a.post("/api/friends/requests", json={"bloom_id": me_b["bloom_id"]})
        self.assertEqual(request.json()["status"], "pending")
        incoming = b.get("/api/friends").json()["incoming"]
        self.assertEqual(len(incoming), 1)
        self.assertEqual(b.get("/api/inbox").json()["count"], 1)
        self.assertEqual(c.post(f"/api/friends/requests/{incoming[0]['request_id']}/accept").status_code, 404)
        self.assertEqual(b.post(f"/api/friends/requests/{incoming[0]['request_id']}/accept").status_code, 200)
        self.assertEqual(len(a.get("/api/friends").json()["friends"]), 1)

        # --- Twin Bloom project ---
        project = a.post(
            "/api/projects",
            json={"title": "Us", "mode": "twin", "invite_bloom_id": me_b["bloom_id"], "shared_recipe": recipe("us")},
        ).json()
        pid = project["id"]
        invited_view = b.get(f"/api/projects/{pid}").json()
        self.assertEqual(invited_view["my_status"], "invited")
        self.assertNotIn("contributions", invited_view)  # nothing private before accepting
        self.assertEqual(c.get(f"/api/projects/{pid}").status_code, 404)
        self.assertEqual(b.post(f"/api/projects/{pid}/accept").json()["my_status"], "active")

        photo_a = self.upload(a, kind="contribution")
        photo_b = self.upload(b, kind="contribution", color=(10, 120, 60))
        # b cannot submit a's photo as their own
        self.assertEqual(b.put(f"/api/projects/{pid}/contribution", json={"items": [{"media_id": photo_a["id"]}]}).status_code, 404)
        a.put(f"/api/projects/{pid}/contribution", json={"items": [{"media_id": photo_a["id"], "photo": {"zoom": 1.2}}]})
        view = b.put(
            f"/api/projects/{pid}/contribution",
            json={"items": [{"media_id": photo_b["id"], "flower": {"x": 0.5, "y": 0.6, "scale": 0.4}}]},
        ).json()
        self.assertEqual(len(view["contributions"]), 2)
        # project members can see each other's contributed photos; outsiders cannot
        shared_photo = b.get(photo_a["url"])
        self.assertEqual(shared_photo.status_code, 200)
        self.assertIn("no-cache", shared_photo.headers["cache-control"])  # re-checked on every view
        self.assertEqual(c.get(photo_a["url"]).status_code, 404)
        # twin mode allows one photo each
        two_items = {"items": [{"media_id": photo_b["id"]}, {"media_id": photo_b["id"]}]}
        self.assertEqual(b.put(f"/api/projects/{pid}/contribution", json=two_items).status_code, 422)
        # shared layout / theme, saved to a chosen album
        a.patch(f"/api/projects/{pid}", json={"layout": "polaroid-pair", "theme_state": {"preset": "polaroid"}})
        self.assertEqual(b.get(f"/api/projects/{pid}").json()["layout"], "polaroid-pair")
        album_b = b.post("/api/albums", json={"name": "Together"}).json()
        final_b = self.upload(b, kind="photo")
        saved = b.post(
            "/api/journal",
            json={
                "entry_type": "composition",
                "photo_media_id": final_b["id"],
                "project_id": pid,
                "album_ids": [album_b["id"]],
                "edit_state": {"layout": "polaroid-pair"},
            },
        ).json()
        self.assertEqual({p["display_name"] for p in saved["participants"]}, {"Asha", "Bindu"})
        # owner revokes b: b loses access and b's photos disappear from the project
        self.assertEqual(a.delete(f"/api/projects/{pid}/members/{me_b['bloom_id']}").status_code, 204)
        self.assertEqual(b.get(f"/api/projects/{pid}").status_code, 404)
        self.assertEqual(b.get(photo_a["url"]).status_code, 404)
        self.assertEqual(a.get(photo_b["url"]).status_code, 404)
        self.assertEqual(len(a.get(f"/api/projects/{pid}").json()["contributions"]), 1)
        # b's own journal copy stays b's
        self.assertEqual(b.get(saved["photo_url"]).status_code, 200)
        # invite again, b leaves on their own
        a.post(f"/api/projects/{pid}/invite", json={"bloom_id": me_b["bloom_id"]})
        b.post(f"/api/projects/{pid}/accept")
        self.assertEqual(b.post(f"/api/projects/{pid}/leave").status_code, 204)
        self.assertEqual(a.post(f"/api/projects/{pid}/leave").status_code, 409)
        self.assertEqual(a.delete(f"/api/projects/{pid}").status_code, 204)

        # --- Live Bloom ---
        ice = a.get("/api/live/ice").json()
        self.assertTrue(ice["iceServers"])
        room = a.post("/api/live/rooms", json={"friend_bloom_id": me_b["bloom_id"]}).json()
        self.assertEqual(c.get(f"/api/live/rooms/{room['id']}").status_code, 404)
        with live_server() as base:
            ws_url = base.replace("http", "ws") + f"/api/live/ws/{room['id']}"
            with ws_connect(ws_url, a) as ws_a:
                welcome_a = recv(ws_a)
                self.assertEqual(welcome_a["type"], "welcome")
                self.assertFalse(welcome_a["polite"])
                self.assertEqual(b.get("/api/inbox").json()["live_invites"][0]["id"], room["id"])
                with ws_connect(ws_url, b) as ws_b:
                    welcome_b = recv(ws_b)
                    self.assertTrue(welcome_b["polite"])
                    self.assertEqual(welcome_b["peers"][0]["bloom_id"], me_a["bloom_id"])
                    self.assertEqual(recv(ws_a)["type"], "peer-joined")
                    send(ws_a, {"type": "signal", "data": {"description": {"type": "offer", "sdp": "v=0"}}})
                    relayed = recv(ws_b)
                    self.assertEqual(relayed["type"], "signal")
                    self.assertEqual(relayed["data"]["description"]["type"], "offer")
                    send(ws_b, {"type": "state", "patch": {"theme": "polaroid", "evil": 1}})
                    self.assertEqual(recv(ws_a)["state"], {"theme": "polaroid"})
                    recv(ws_b)  # b also receives the state echo
                    capture = self.upload(b, kind="capture")
                    send(ws_b, {"type": "captured", "round_id": "r1", "media_id": capture["id"]})
                    self.assertEqual(recv(ws_a)["type"], "captured")
                    self.assertEqual(a.get(capture["url"]).status_code, 200)  # shared inside the room
                    self.assertEqual(c.get(capture["url"]).status_code, 404)
                    # a cannot claim b's photo as their own capture: no broadcast follows
                    send(ws_a, {"type": "captured", "round_id": "r2", "media_id": photo_b["id"]})
                    send(ws_a, {"type": "ping"})
                    self.assertEqual(recv(ws_b)["type"], "captured")  # b's own r1 echo
                    self.assertEqual(recv(ws_a)["type"], "pong")
                self.assertEqual(recv(ws_a)["type"], "peer-left")
            # outsiders and foreign origins cannot open the socket
            with self.assertRaises(Exception):
                with ws_connect(ws_url, c) as ws_c:
                    recv(ws_c)
            with self.assertRaises(Exception):
                with ws_connect(ws_url, a, origin="https://evil.example") as ws_e:
                    recv(ws_e)
        self.assertEqual(a.post(f"/api/live/rooms/{room['id']}/close").json()["status"], "closed")

        # removing a friend
        self.assertEqual(a.delete(f"/api/friends/{me_b['bloom_id']}").status_code, 204)
        self.assertEqual(a.get("/api/friends").json()["friends"], [])

    def test_05_chat_and_google_sign_in(self) -> None:
        alice, _ = self.client("chatalice", "Alice")
        bob, bob_user = self.client("chatbob", "Bob")
        stranger, _ = self.client("chatstranger", "Stranger")

        request = alice.post("/api/friends/requests", json={"bloom_id": bob_user["bloom_id"]})
        self.assertEqual(request.status_code, 201)
        request_id = bob.get("/api/friends").json()["incoming"][0]["request_id"]
        self.assertEqual(bob.post(f"/api/friends/requests/{request_id}/accept").status_code, 200)

        created = alice.post("/api/chats/dm", json={"bloom_id": bob_user["bloom_id"]})
        self.assertEqual(created.status_code, 201, created.text)
        thread = created.json()
        self.assertEqual(thread["type"], "dm")
        self.assertEqual(thread["title"], "Bob")
        self.assertEqual(alice.post("/api/chats/dm", json={"bloom_id": bob_user["bloom_id"]}).json()["id"], thread["id"])
        self.assertEqual(stranger.get(f"/api/chats/{thread['id']}/messages").status_code, 404)

        shared_photo = self.upload(alice)
        with live_server() as base_url:
            ws_url = base_url.replace("http://", "ws://") + "/api/ws"
            with ws_connect(ws_url, bob) as bob_ws:
                self.assertEqual(recv(bob_ws)["type"], "welcome")
                send(bob_ws, {"type": "subscribe", "channel": f"chat:{thread['id']}"})
                self.assertEqual(recv(bob_ws)["type"], "subscribed")
                with ws_connect(ws_url, alice) as alice_ws:
                    self.assertEqual(recv(alice_ws)["type"], "welcome")
                    send(alice_ws, {"type": "subscribe", "channel": f"chat:{thread['id']}"})
                    self.assertEqual(recv(alice_ws)["type"], "subscribed")
                    sent = alice.post(
                        f"/api/chats/{thread['id']}/messages",
                        json={"text": "Hi Bob", "media_id": shared_photo["id"]},
                    )
                    self.assertEqual(sent.status_code, 201, sent.text)
                    event = recv(bob_ws)
                    self.assertEqual(event["type"], "chat:message")
                    self.assertEqual(event["message"]["text"], "Hi Bob")
                    self.assertFalse(event["message"]["is_you"])
                    self.assertEqual(recv(bob_ws)["type"], "chat:notify")
                    reacted = bob.post(
                        "/api/reactions",
                        json={"target_type": "message", "target_id": str(sent.json()["id"]), "emoji": "🌸"},
                    )
                    self.assertEqual(reacted.status_code, 200, reacted.text)
                    self.assertTrue(reacted.json()["added"])
                    self.assertEqual(reacted.json()["reactions"], [{"emoji": "🌸", "count": 1, "reacted": True}])
                    reaction_event = recv(alice_ws)
                    self.assertEqual(reaction_event["type"], "chat:reaction")
                    self.assertEqual(reaction_event["messageId"], sent.json()["id"])
                    heart = bob.post(
                        "/api/reactions",
                        json={"target_type": "message", "target_id": str(sent.json()["id"]), "emoji": "❤️"},
                    )
                    self.assertTrue(heart.json()["added"])
                    self.assertIn(
                        {"emoji": "❤️", "count": 1, "reacted": True},
                        heart.json()["reactions"],
                    )
                    heart_event = recv(alice_ws)
                    self.assertEqual(heart_event["type"], "chat:reaction")
                    self.assertIn({"emoji": "❤️", "count": 1}, heart_event["reactions"])
                    with_reaction = bob.get(f"/api/chats/{thread['id']}/messages").json()[0]
                    self.assertIn({"emoji": "❤️", "count": 1, "reacted": True}, with_reaction["reactions"])
                    self.assertIn({"emoji": "🌸", "count": 1, "reacted": True}, with_reaction["reactions"])
                    duplicate = bob.post(
                        "/api/reactions",
                        json={"target_type": "message", "target_id": str(sent.json()["id"]), "emoji": "🌸"},
                    )
                    self.assertFalse(duplicate.json()["added"])
                    removed = bob.request(
                        "DELETE",
                        "/api/reactions",
                        headers=HEADERS,
                        json={"target_type": "message", "target_id": str(sent.json()["id"]), "emoji": "🌸"},
                    )
                    self.assertEqual(removed.status_code, 200, removed.text)
                    self.assertTrue(removed.json()["removed"])
                    self.assertEqual(removed.json()["reactions"], [{"emoji": "❤️", "count": 1, "reacted": True}])
                    removal_event = recv(alice_ws)
                    self.assertEqual(removal_event["type"], "chat:reaction")
                    self.assertEqual(removal_event["reactions"], [{"emoji": "❤️", "count": 1}])
                    remove_heart = bob.request(
                        "DELETE",
                        "/api/reactions",
                        headers=HEADERS,
                        json={"target_type": "message", "target_id": str(sent.json()["id"]), "emoji": "❤️"},
                    )
                    self.assertTrue(remove_heart.json()["removed"])
                    self.assertEqual(remove_heart.json()["reactions"], [])
                    removal_event = recv(alice_ws)
                    self.assertEqual(removal_event["type"], "chat:reaction")
                    self.assertEqual(removal_event["reactions"], [])
        received = bob.get(f"/api/chats/{thread['id']}/messages")
        self.assertEqual(received.status_code, 200)
        self.assertEqual(received.json()[0]["text"], "Hi Bob")
        self.assertEqual(received.json()[0]["sender"]["display_name"], "Alice")
        self.assertFalse(received.json()[0]["is_you"])
        self.assertEqual(received.json()[0]["reactions"], [])
        self.assertEqual(alice.get(f"/api/reactions?target_type=message&target_id={sent.json()['id']}").json(), [])
        self.assertEqual(stranger.post(
            "/api/reactions",
            json={"target_type": "message", "target_id": str(sent.json()["id"]), "emoji": "🌸"},
        ).status_code, 404)
        self.assertEqual(bob.get(received.json()[0]["media_url"]).status_code, 200)
        self.assertEqual(stranger.get(received.json()[0]["media_url"]).status_code, 404)
        self.assertEqual(bob.post(f"/api/chats/{thread['id']}/read").json()["ok"], True)
        self.assertEqual(next(t for t in bob.get("/api/chats").json() if t["id"] == thread["id"])["unread"], 0)
        self.assertEqual(alice.post(f"/api/chats/{thread['id']}/messages", json={"text": " "}).status_code, 422)
        self.assertEqual(alice.post("/api/chats/dm", json={"bloom_id": stranger.get("/api/auth/me").json()["bloom_id"]}).status_code, 403)

        group = alice.post(
            "/api/chats/group",
            json={"title": "Friends", "member_bloom_ids": [bob_user["bloom_id"]]},
        )
        self.assertEqual(group.status_code, 201, group.text)
        self.assertEqual(len(group.json()["members"]), 2)
        removed = alice.delete(f"/api/chats/{group.json()['id']}/members/{bob_user['bloom_id']}")
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(
            bob.post(f"/api/chats/{group.json()['id']}/messages", json={"text": "no longer allowed"}).status_code,
            404,
        )

        identity = {
            "sub": "google-subject-123",
            "email": "google@example.com",
            "email_verified": True,
            "name": "Google Bloom",
        }
        google_client = TestClient(app, headers=HEADERS)
        with patch("app.routers.auth.verify_google_credential", return_value=identity):
            first = google_client.post("/api/auth/google", json={"credential": "test-token"})
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()["display_name"], "Google Bloom")
            self.assertEqual(google_client.get("/api/auth/me").json()["id"], first.json()["id"])
            second = google_client.post("/api/auth/google", json={"credential": "test-token"})
            self.assertEqual(second.json()["id"], first.json()["id"])
            self.assertEqual(
                google_client.post(
                    "/api/auth/login",
                    json={"username": first.json()["username"], "password": "no-password"},
                ).status_code,
                401,
            )

        with patch(
            "app.routers.auth.verify_google_credential",
            return_value={**identity, "email_verified": False},
        ):
            rejected = TestClient(app, headers=HEADERS).post("/api/auth/google", json={"credential": "test-token"})
            self.assertEqual(rejected.status_code, 401)

    def test_06_neon_auth_email_sign_in(self) -> None:
        """A Neon Auth JWT signed with the branch key creates, then reuses, one Bloom account."""
        from dataclasses import replace
        from datetime import datetime, timedelta, timezone

        import jwt
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from app.routers import auth as auth_router

        base_url = "https://ep-test-123.neonauth.example.aws.neon.tech/neondb/auth"
        issuer = "https://ep-test-123.neonauth.example.aws.neon.tech"
        signing_key = Ed25519PrivateKey.generate()
        other_key = Ed25519PrivateKey.generate()

        class FakeJwks:
            def get_signing_key_from_jwt(self, _token: str):
                return type("Key", (), {"key": signing_key.public_key()})()

        def token(key=signing_key, **overrides) -> str:
            now = datetime.now(timezone.utc)
            claims = {
                "sub": "neon-user-abc123",
                "email": "petal@example.com",
                "name": "Petal  Neon",
                "iss": issuer,
                "aud": issuer,
                "iat": now,
                "exp": now + timedelta(minutes=15),
                **overrides,
            }
            return jwt.encode(claims, key, algorithm="EdDSA")

        neon_settings = replace(
            auth_router.settings, neon_auth_base_url=base_url, neon_auth_jwks_url=f"{base_url}/.well-known/jwks.json"
        )
        with patch.object(auth_router, "settings", neon_settings), patch.object(
            auth_router, "_neon_jwks_client", return_value=FakeJwks()
        ):
            config = TestClient(app).get("/api/auth/config").json()
            self.assertEqual(config["neon_auth_url"], base_url)

            client = TestClient(app, headers=HEADERS)
            first = client.post("/api/auth/neon", json={"token": token()})
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()["display_name"], "Petal Neon")
            self.assertTrue(first.json()["username"].startswith("n"))
            self.assertEqual(client.get("/api/auth/me").json()["id"], first.json()["id"])

            again = TestClient(app, headers=HEADERS).post("/api/auth/neon", json={"token": token()})
            self.assertEqual(again.json()["id"], first.json()["id"])

            reset_login_rate()
            rejected = {
                "wrong key": token(key=other_key),
                "wrong issuer": token(iss="https://evil.example.com"),
                "expired": token(exp=datetime.now(timezone.utc) - timedelta(minutes=5)),
                "no subject": token(sub=""),
            }
            for label, bad in rejected.items():
                with self.subTest(label):
                    response = TestClient(app, headers=HEADERS).post("/api/auth/neon", json={"token": bad})
                    self.assertEqual(response.status_code, 401, response.text)

        # Without Neon Auth settings the endpoint reports it is not configured.
        unconfigured = replace(auth_router.settings, neon_auth_base_url="", neon_auth_jwks_url="")
        with patch.object(auth_router, "settings", unconfigured):
            response = TestClient(app, headers=HEADERS).post("/api/auth/neon", json={"token": token()})
            self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
