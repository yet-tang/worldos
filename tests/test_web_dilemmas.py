import json
import re
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import quote
from urllib.request import Request, urlopen

from worldos_core.web_console_control import make_console_handler


def test_ration_promises_are_optional_and_cast_roles_reach_the_story_console(tmp_path):
    handler = make_console_handler(tmp_path / "world.db")
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def read(path, *, cookie="", data=None):
            request = Request(
                base + path,
                data=None if data is None else json.dumps(data).encode(),
                headers={"Cookie": cookie, "Content-Type": "application/json"},
            )
            with urlopen(request, timeout=10) as response:
                return response.read().decode(), response.headers

        try:
            creator, _ = read("/")
            checkbox = re.findall(r'<input [^>]*id="socialDilemmas"[^>]*>', creator)
            assert len(checkbox) == 1 and 'type="checkbox"' in checkbox[0]
            assert "checked" not in checkbox[0] and 'name="conflict"' not in checkbox[0]
            assert "social_dilemmas:$('socialDilemmas').checked" in creator
            for enabled in (False, True):
                created, _ = read(
                    "/api/worlds",
                    data={
                        "name": "小镇",
                        "population": 3,
                        "location_count": 1,
                        "social_dilemmas": enabled,
                        "cast": [{"name": "林<舟>", "role": "protagonist"}],
                    },
                )
                page, headers = read(json.loads(created)["inspect_url"])
                cookie = headers["Set-Cookie"].split(";")[0]
                overview = json.loads(read("/api/overview", cookie=cookie)[0])
                assert overview["summary"]["flags"].get("social_dilemmas", False) is enabled
                key = overview["actors"][0]["actor_id"]
                resident = json.loads(read("/api/actor/" + quote(key), cookie=cookie)[0])
                assert resident["entity"]["components"]["identity"]["role"] == "protagonist"
                assert "storyRoleTag(identity.role)" in page
                assert "social.promise_mediated" in page and "social.promise_forgiven" in page
                assert "粮食之约" in page and "Ration promises" in page
                assert "林<舟>" not in page and "esc(storyRationLine" in page
        finally:
            server.shutdown()
            worker.join(timeout=5)
