"""The console introduces private experiences only when inspecting their owner."""

import json
import re
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import quote
from urllib.request import Request, urlopen

from worldos_core.runner import WorldRunner
from worldos_core.web_console_control import make_console_handler
from worldos_core.world_creator import WorldCatalog


def test_character_lives_console_is_opt_in_and_shows_only_personal_evidence(tmp_path):
    handler = make_console_handler(tmp_path / "world.db")
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        secret = "我见过那封信。<em>只有我知道</em>"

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
            inputs = re.findall(r'<input [^>]*id="characterLives"[^>]*>', creator)
            assert len(inputs) == 1 and 'type="checkbox"' in inputs[0]
            assert "checked" not in inputs[0] and 'name="conflict"' not in inputs[0]
            assert "character_lives:$('characterLives').checked" in creator
            created, _ = read(
                "/api/worlds",
                data={
                    "name": "渡舟村",
                    "population": 2,
                    "location_count": 2,
                    "character_lives": True,
                    "cast": [
                        {"name": "宴", "life_goal": "care", "secrets": [{"text": secret}]},
                        {"name": "岸"},
                    ],
                },
            )
            page, headers = read(json.loads(created)["inspect_url"])
            cookie = headers["Set-Cookie"].split(";")[0]
            assert "storyLifeSection(a)" in page
            assert "秘密与倾诉" in page and "In confidence" in page
            assert "esc(p.text)" in page and "storyPrivateEvent(e)" in page
            assert "const view=beginStoryView(id)" in page
            assert "const view=beginStoryView(null)" in page
            assert "narrative.perspective_actor_id!==id" in page
            assert secret not in page

            town = WorldCatalog(tmp_path).list_worlds()[0]
            with WorldRunner(town.database_path) as runner:
                runner.run(1)

            overview = json.loads(read("/api/overview", cookie=cookie)[0])
            assert overview["summary"]["flags"]["character_lives"] is True
            assert not overview["summary"]["flags"].get("social_dilemmas")
            assert secret not in str(overview)
            owner, witness = (quote(a["actor_id"]) for a in overview["actors"])
            profile = json.loads(read("/api/actor/" + owner, cookie=cookie)[0])
            assert profile["entity"]["components"]["aspiration"]["kind"] == "care"
            assert any(
                o["fact_type"] == "confidence.formed" and o["data"]["payload"]["text"] == secret
                for o in profile["observations"]
            )
            assert secret in str(json.loads(read("/api/narrative?actor=" + owner, cookie=cookie)[0]))
            for endpoint in ("/api/actor/", "/api/narrative?actor="):
                assert secret not in str(json.loads(read(endpoint + witness, cookie=cookie)[0]))
        finally:
            server.shutdown()
            thread.join(timeout=5)
