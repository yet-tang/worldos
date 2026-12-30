"""Readable fictional work records. Private decisions stay out of public outcomes."""

import json
import re
import sys

from examples.one_bowl import describe, main, personal
from worldos_core.narrator import NarrativeEvent
from worldos_core.web_console import CREATOR_HTML, _localized_inspector_html
from worldos_core.web_console_story import _story_html

NAMES = {"a": "青石", "b": "九娘", "c": "冬生", "d": "文吉"}


def _event(kind, **fields):
    return NarrativeEvent(
        event_id="shift-2",
        tick=2,
        sequence=45,
        phase="module",
        actor_id="a",
        event_type=kind,
        payload={"site": "修堤", "location_id": "农田", **fields},
    )


def test_work_site_fields_are_optional_and_require_character_lives():
    inputs = re.findall(r'<input [^>]*id="workSites"[^>]*>', CREATOR_HTML)
    assert len(inputs) == 1 and 'type="checkbox"' in inputs[0]
    assert "disabled" in inputs[0] and "checked" not in inputs[0]
    assert 'name="conflict"' not in inputs[0]
    assert "work.disabled=!$('characterLives').checked" in CREATOR_HTML
    assert "if(work.disabled) work.checked=false" in CREATOR_HTML
    assert "config.work_sites=[{" in CREATOR_HTML
    assert 'id="workShifts" type="number" min="1" max="1000"' in CREATOR_HTML
    assert 'id="workPay" type="number" min="2" max="20" step="2"' in CREATOR_HTML
    assert "第一个地点" in CREATOR_HTML


def test_public_result_does_not_assume_each_contender_won_or_infer_motives():
    team = _event(
        "work.awarded",
        workers=["a", "b"],
        contenders=["a", "b", "c"],
        pay=6,
        yielded={"d": "c"},
        remaining=0,
        contested=True,
    )
    line = describe(team, NAMES)
    assert "修堤" in line and "农田" in line
    assert "青石和九娘" in line and "各得3份粮" in line
    assert "冬生没接到" in line and "文吉让冬生" in line
    assert "最后一班" in line
    solo = _event(
        "work.awarded",
        workers=["a"],
        contenders=["a"],
        pay=4,
        yielded={},
        remaining=2,
        contested=False,
    )
    line = describe(solo, NAMES)
    assert "青石" in line and "4份粮" in line and "还剩2班" in line
    assert "竞争" not in line and "各得" not in line


def test_private_willingness_is_not_an_award():
    choice = _event(
        "work.choice",
        choice="team",
        target_id="b",
        reason="trust",
        fatigue_cost=3,
        forgone={"resource": "food", "quantity": 2},
    )
    assert describe(choice, NAMES) == ""
    line = personal(choice, NAMES)
    assert "愿意和九娘搭伙" in line and "信得过" in line
    assert "疲劳+3" in line and "少产2份粮" in line and "各得" not in line
    yielding = _event(
        "work.choice", choice="yield", target_id="b", reason="loyalty", fatigue_cost=0
    )
    text = personal(yielding, NAMES)
    assert "让九娘" in text and "少产" not in text and "疲劳" not in text


def test_bilingual_work_section_filters_private_and_escapes_all_public_fields():
    page = _story_html(_localized_inspector_html())
    private = page.split("const STORY_PRIVATE_FACTS=new Set([", 1)[1].split("]);", 1)[0]
    assert "'work.choice'" in private and "'work.awarded'" not in private
    assert "storyPrivateEvent(e)" in page
    assert "我的取舍" in page and "My work decisions" in page
    assert "actorId===id" in page and "o.observer_id!==id" in page
    assert "esc(storyWorkAward(" in page and "esc(storyWorkChoice(" in page
    assert "work.awarded" in page and "esc(eventLabel(e.event_type))" in page


def test_cli_witness_sees_lost_work_but_not_a_neighbors_intentions(
    tmp_path, monkeypatch, capsys
):
    resident = {
        "location": "农田",
        "food": 1,
        "wallet": 0,
        "hunger": 20,
        "life_goal": "standing",
        "job": {"resource": "wood", "rate": 1},
        "personality": {
            "sociability": 0,
            "generosity": 0,
            "assertiveness": 60,
            "risk_tolerance": 45,
        },
    }
    path = tmp_path / "site.json"
    path.write_text(
        json.dumps(
            {
                "name": "江堤",
                "population": 4,
                "location_count": 2,
                "character_lives": True,
                "work_sites": [{"name": "修堤", "pay": 4, "shifts": 1}],
                "cast": [
                    {**resident, "name": "青石", "relationships": {"九娘": -10}},
                    {**resident, "name": "九娘", "relationships": {"青石": -10}},
                    {**resident, "name": "冬生", "food": 20},
                    {**resident, "name": "文吉", "location": "集市"},
                ],
            }
        ),
        encoding="utf-8",
    )

    def read(actor):
        monkeypatch.setattr(
            sys,
            "argv",
            ["one_bowl.py", "--config", str(path), "--ticks", "1", "--actor", actor],
        )
        main()
        return capsys.readouterr().out

    applicant = read("青石")
    assert "青石眼下缺粮" in applicant and "九娘眼下缺粮" not in applicant
    assert "少产1份木材" in applicant
    witness = read("冬生")
    assert "修堤" in witness and "没接到活" in witness
    assert "少产" not in witness and "眼下缺粮" not in witness
    assert "修堤" not in read("文吉")
