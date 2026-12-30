"""Creation and perspective boundaries for the resident's private decisions."""

import json
import re
from pathlib import Path

from worldos_core.runner import WorldRunner
from worldos_core.web_console import CREATOR_HTML, _localized_inspector_html
from worldos_core.web_console_story import _story_html
from worldos_core.web_inspector import WebInspectorService
from worldos_core.world_creator import WorldCatalog, WorldConfig


def test_inner_conflicts_require_lives_and_do_not_set_initial_conflicts():
    inputs = re.findall(r'<input [^>]*id="innerConflicts"[^>]*>', CREATOR_HTML)
    assert len(inputs) == 1 and 'type="checkbox"' in inputs[0]
    assert "disabled" in inputs[0] and "checked" not in inputs[0]
    assert 'name="conflict"' not in inputs[0]
    assert "$('characterLives').onchange=syncInnerConflicts" in CREATOR_HTML
    assert "field.disabled=!$('characterLives').checked" in CREATOR_HTML
    assert "if(field.disabled) field.checked=false" in CREATOR_HTML
    assert (
        "inner_conflicts:$('characterLives').checked&&$('innerConflicts').checked"
        in CREATOR_HTML
    )


def test_choice_history_is_bilingual_private_and_escaped():
    page = _story_html(_localized_inspector_html())
    private = page.split("const STORY_PRIVATE_FACTS=new Set([", 1)[1].split("]);", 1)[0]
    assert "'choice.weighed'" in private and "'choice.reflected'" in private
    assert "storyPrivateEvent(e)" in page
    assert "id!==selectedActor" in page and "o.observer_id!==id" in page
    assert "actorId===id" in page and "storyChoices(choices" in page
    assert "两难与取舍" in page and "Difficult choices" in page
    assert (
        "actorLabel(option.target_id)" in page
        and "placeLabel(option.location_id)" in page
    )
    assert "esc(chosen)" in page and "esc(alternative)" in page
    assert "esc(reason)" in page and "lesson.choice_id" in page
    assert "p.lesson.changed" in page and "entry.reflections.push" in page


def test_resident_view_links_the_decision_to_its_consequence_and_later_recall(tmp_path):
    source = Path(__file__).parents[1] / "examples" / "old_ferry.json"
    config = WorldConfig.model_validate_json(source.read_text(encoding="utf-8"))
    town = WorldCatalog(tmp_path).create(config)
    with WorldRunner(town.database_path) as runner:
        runner.run(13)
        service = WebInspectorService(runner.store)
        overview = service.overview()
        assert overview["summary"]["flags"]["inner_conflicts"] is True
        owner, creditor, neighbor = (
            person["actor_id"] for person in overview["actors"]
        )
        private = {
            (o["tick"], o["fact_type"]): o["data"]["payload"]
            for o in service.actor(owner)["observations"]
            if o["fact_type"] in {"choice.weighed", "choice.reflected"}
        }
        first = private[7, "choice.weighed"]
        later = private[9, "choice.reflected"]
        recalled = private[13, "choice.weighed"]["lesson"]
        assert first["chosen"]["motivation"] == "security"
        assert first["alternative"]["motivation"] == "reciprocity"
        assert first["choice_id"] == later["choice_id"] == recalled["choice_id"]
        assert later["reason"] == "missed_deadline" and recalled["changed"] is True
        assert "choice.reflected" in json.dumps(service.narrative(actor_id=owner))
        # Seeing the repayment does not reveal the debtor's private deliberation.
        for actor in (creditor, neighbor):
            view = service.narrative(actor_id=actor)
            assert any(e["event_type"] == "social.repaid" for e in view["events"])
            for payload in (service.actor(actor), view):
                assert "choice.weighed" not in json.dumps(payload)
                assert "choice.reflected" not in json.dumps(payload)
