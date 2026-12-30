"""The two owners can compare their account without reading one another's mind."""

import json
import sys

from examples.one_bowl import describe, main, partnership_record, personal
from worldos_core.narrator import NarrativeEvent
from worldos_core.web_console import _localized_inspector_html
from worldos_core.web_console_story import _story_html

NAMES = {"a": "姜禾", "b": "林雨", "c": "石三"}


def _event(kind, **fields):
    return NarrativeEvent(
        event_id="meeting",
        tick=2,
        sequence=6,
        phase="module",
        actor_id="a",
        subject_ids=("a",) if kind == "choice" else ("a", "b"),
        event_type=f"partnership.{kind}",
        payload={
            "location_id": "农田",
            "members": ["a", "b"],
            "partnership_id": "field",
            **fields,
        },
    )


def test_willingness_is_private_and_separate_from_joint_ownership():
    choice = _event(
        "choice",
        target_id="b",
        action="invest",
        reason="cooperation",
        request=0,
        fatigue_cost=0,
    )
    assert describe(choice, NAMES) == ""
    line = partnership_record(choice, NAMES, "a")
    assert "愿意出一份粮和林雨合伙" in line and "共存" not in line
    assert partnership_record(choice, NAMES, "b") == ""
    assert partnership_record(choice, NAMES, "c") == ""

    agreement = _event("formed", stock=2)
    assert describe(agreement, NAMES) == ""
    shared = partnership_record(agreement, NAMES, "b")
    assert "姜禾和林雨" in shared and "各出一份粮" in shared and "共存2份粮" in shared
    assert partnership_record(agreement, NAMES, "a") == shared
    assert partnership_record(agreement, NAMES, "c") == ""


def test_pair_can_distinguish_a_refusal_from_an_unfilled_request():
    e = _event(
        "settled",
        stock=2,
        harvest=1,
        workers=["a"],
        requests={"a": 2, "b": 2},
        payouts={"a": 1, "b": 2},
        refused=["a"],
        supported=["b"],
        labor={"a": 4, "b": 2},
        drawn={"a": 3, "b": 5},
    )
    line = partnership_record(e, NAMES, "b")
    assert "姜禾出力，收成1份粮" in line
    assert "姜禾想领2份，实领1份" in line and "姜禾想多领一份，对方没答应" in line
    assert "同意林雨多领一份" in line and "林雨出力2回、领粮5份" in line
    assert "共存2份粮" in line and "怨气" not in line
    assert partnership_record(e, NAMES, "c") == ""
    e.payload["refused"] = []
    limited = partnership_record(e, NAMES, "a")
    assert "实领1份" in limited and "没答应" not in limited


def test_work_cost_and_personal_reaction_are_separate_from_final_shares():
    choice = _event(
        "choice",
        target_id="b",
        action="work",
        reason="reciprocity",
        request=1,
        fatigue_cost=4,
        forgone={"quantity": 1, "resource": "cloth"},
    )
    line = partnership_record(choice, NAMES, "a")
    assert "记着以前的人情" in line and "想领1份粮" in line
    assert "疲劳+4" in line and "少产1份布料" in line
    reaction = choice.model_copy(
        update={
            "event_type": "bond.changed",
            "payload": {
                "other_id": "b",
                "reason": "partnership.settled",
                "trust_delta": 0,
                "affinity_delta": 0,
                "grievance_delta": 2,
            },
        }
    )
    assert "合伙结算后，姜禾对林雨的感受变了 · 怨气+2" in personal(reaction, NAMES)
    closing = _event("dissolved", stock=0, payouts={"a": 2, "b": 1}, initiators=[])
    line = partnership_record(closing, NAMES, "b")
    assert "姜禾分得2份" in line and "林雨分得1份" in line
    assert "提出散伙" not in line and "怨气" not in line
    closing.payload["initiators"] = ["b"]
    assert "林雨提出散伙" in partnership_record(closing, NAMES, "a")


def test_bilingual_books_are_private_escaped_and_matched_by_partnership():
    page = _story_html(_localized_inspector_html())
    private = page.split("const STORY_PRIVATE_FACTS=new Set([", 1)[1].split("]);", 1)[0]
    for suffix in ("formed", "choice", "settled", "dissolved"):
        assert f"'partnership.{suffix}'" in private
    assert "'partnerships','partnership_estates'" in page
    assert "合伙 · 两人的账" in page and "Partnership · Shared account" in page
    assert "o.observer_id!==id" in page and "!p.members?.includes(id)" in page
    assert "type==='partnership.choice'&&actorId!==id" in page
    assert "${o.tick}/${p.partnership_id}" in page
    assert "esc(storyPartnershipChoice(choice))" in page and "esc(line)" in page


def test_cli_partners_share_the_books_but_keep_their_own_costs(
    tmp_path, monkeypatch, capsys
):
    def resident(name, partner, resource):
        return {
            "name": name,
            "food": 2,
            "hunger": 10,
            "personality": {"sociability": 90, "generosity": 95},
            "relationships": {partner: 80},
            "life_goal": "care",
            "job": {"resource": resource, "rate": 1},
        }

    path = tmp_path / "field.json"
    path.write_text(
        json.dumps(
            {
                "name": "溪口",
                "seed": "share",
                "population": 3,
                "location_count": 1,
                "character_lives": True,
                "partnerships": True,
                "cast": [
                    resident("姜禾", "林雨", "cloth"),
                    resident("林雨", "姜禾", "tools"),
                    {"name": "石三", "food": 1, "job": None},
                ],
            }
        ),
        encoding="utf-8",
    )

    def read(name, *flags):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "one_bowl.py",
                "--config",
                str(path),
                "--ticks",
                "2",
                "--actor",
                name,
                *flags,
            ],
        )
        main()
        return capsys.readouterr().out

    first, second = read("姜禾"), read("林雨")
    for line in (first, second):
        assert "各出一份粮" in line and "姜禾和林雨出力" in line
        assert "收成3份粮" in line and "合伙结算后" in line
    assert "少产1份布料" in first and "少产1份工具" not in first
    assert "少产1份工具" in second and "少产1份布料" not in second
    assert "合伙" not in read("石三")
    assert "合伙" not in read("姜禾", "--no-partnerships")
