"""Run a disposable town and read its history through one resident's eyes."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from worldos_core.inspector import WorldInspector
from worldos_core.narrator import NarrativeEvent, NarratorReadAPI
from worldos_core.runner import WorldRunner
from worldos_core.world import replay_world
from worldos_core.world_creator import (
    WorldCatalog,
    WorldConfig,
    compile_bootstrap_events,
)

GOALS = {
    "security": "存下自己的口粮",
    "belonging": "结交信得过的朋友",
    "care": "分粮帮助别人",
    "discovery": "走遍当地",
    "standing": "靠履约还债立足",
}
WORK_REASONS = {
    "need": "眼下缺粮",
    "reserve": "想多存点粮",
    "ambition": "想争取这份收入",
    "loyalty": "顾念交情",
    "trust": "信得过对方",
    "reciprocity": "记着以前的人情",
    "grievance": "还记着旧怨",
    "setback": "记得上次落空的经历",
}
PARTNERSHIP_REASONS = {
    "trust": "信得过对方",
    "cooperation": "记得过去一起干活的经历",
    "need": "想补些口粮",
    "reserve": "想多留点余粮",
    "care": "想照应对方",
    "reciprocity": "记着以前的人情",
    "fatigue": "眼下体力不支",
    "alternative": "看中了别的活计",
    "distance": "不在合伙的地方",
    "imbalance": "觉得付出和所得不相称",
    "distrust": "信不过对方",
    "independence": "想自己做主",
    "solidarity": "想和对方一起担着",
    "upkeep": "担心仓里的粮受潮",
}


def work_choice(actor: str, p: dict, names: dict[str, str]) -> str:
    other = names.get(p.get("target_id"), "别人")
    plan = {
        "compete": "决定争取这班活",
        "team": f"愿意和{other}搭伙",
        "yield": f"决定让{other}先去争这班活",
    }[p["choice"]]
    reason = WORK_REASONS.get(p["reason"])
    line = f"「{p['site']}」{actor}{reason + '，' if reason else ''}{plan}。"
    return line + work_cost(p)


def work_cost(p: dict) -> str:
    costs = []
    if p.get("fatigue_cost"):
        costs.append(f"疲劳+{p['fatigue_cost']}")
    if (lost := p.get("forgone")) and lost["quantity"] > 0:
        resource = lost["resource"]
        label = {"food": "粮", "wood": "木材", "cloth": "布料", "tools": "工具"}.get(
            resource, resource
        )
        costs.append(f"本行少产{lost['quantity']}份{label}")
    return "，".join(costs) + "。" if costs else ""


def partnership_record(
    event: NarrativeEvent, names: dict[str, str], viewer_id: str
) -> str:
    """Read the pair's books and only the viewpoint resident's intentions."""
    p = event.payload
    members = p["members"]
    if viewer_id not in members:
        return ""
    if event.event_type == "partnership.choice":
        if event.actor_id != viewer_id:
            return ""
        other = names[p["target_id"]]
        decision = {
            "invest": f"愿意出一份粮和{other}合伙",
            "work": "打算去合种的地里干活",
            "outside": "打算另做别的活",
            "rest": "打算歇一歇",
            "leave": "想散伙",
        }[p["action"]]
        reason = PARTNERSHIP_REASONS.get(p["reason"])
        request = f"，想领{p['request']}份粮" if p["request"] else ""
        if p.get("surplus"):
            request = "，想从余粮中领回自己挣的一份"
        return (
            f"{names[viewer_id]}{reason + '，' if reason else ''}{decision}{request}。"
            + work_cost(p)
        )

    pair = "和".join(names[k] for k in members)
    stock = f"共存{p['stock']}份粮。"
    if event.event_type == "partnership.formed":
        return f"{pair}在{p['location_id']}合伙，各出一份粮。{stock}"
    if event.event_type == "partnership.dissolved":
        initiators = "和".join(names[k] for k in p["initiators"])
        proposal = f"{initiators}提出散伙。" if initiators else ""
        split = "，".join(f"{names[k]}分得{p['payouts'][k]}份" for k in members)
        return f"{proposal}{pair}结束合伙。{split}。{stock}"
    if event.event_type != "partnership.settled":
        return ""
    workers = "和".join(names[k] for k in p["workers"]) or "无人"
    lines = [f"{pair}的合伙账 · {workers}出力，收成{p['harvest']}份粮。"]
    if p.get("spoiled"):
        lines.append(f"无人照看，损耗{p['spoiled']}份粮。")
    for key in members:
        request, paid = p["requests"][key], p["payouts"][key]
        if request or paid:
            lines.append(f"{names[key]}想领{request}份，实领{paid}份。")
        if key in p["refused"]:
            lines.append(f"{names[key]}想多领一份，对方没答应。")
        elif key in p["supported"]:
            lines.append(f"对方同意{names[key]}多领一份。")
    totals = "，".join(
        f"{names[k]}出力{p['labor'][k]}回、领粮{p['drawn'][k]}份" for k in members
    )
    return "".join(lines) + stock + f"两人合伙至今，{totals}。"


def work_award(p: dict, names: dict[str, str]) -> str:
    workers = p["workers"]
    losers = [names[key] for key in p["contenders"] if key not in workers]
    winners = "和".join(names[key] for key in workers)
    line = f"{p['location_id']}的「{p['site']}」，"
    for giver, other in sorted(p["yielded"].items()):
        line += f"{names[giver]}让{names[other]}先去争这班活。"
    if len(workers) == 2:
        line += f"{winners}搭伙做完，各得{p['pay'] // 2}份粮。"
    else:
        line += f"{winners}接到这班活，挣了{p['pay']}份粮。"
    if losers:
        line += f"{'、'.join(losers)}没接到活。"
    return line + (f"还剩{p['remaining']}班。" if p["remaining"] else "这是最后一班。")


def option(item: dict, names: dict[str, str]) -> str:
    other = names.get(item.get("target_id"), "对方")
    return {
        "security": f"向{other}借粮",
        "reciprocity": f"还{other}的人情",
        "care": f"分粮给{other}",
        "curiosity": f"去{item.get('location_id')}看看",
        "belonging": f"找{other}聊聊",
        "status": f"找{other}理论",
    }[item["motivation"]]


def personal(event: NarrativeEvent, names: dict[str, str]) -> str:
    """Called only on events already visible to the selected resident."""
    kind, p = event.event_type, event.payload
    actor = names.get(event.actor_id)
    if kind == "work.choice" and actor:
        return work_choice(actor, p, names)
    if kind == "choice.weighed":
        line = f"{actor}也想{option(p['alternative'], names)}，最终选择{option(p['chosen'], names)}。"
        if lesson := p.get("lesson"):
            change = "改变了这次决定" if lesson["changed"] else "让这个念头更坚定了"
            line += f"第{lesson['tick']}回合的经历{change}。"
        return line
    if kind == "choice.reflected":
        reason = {
            "first_visit": "第一次到了没去过的地方",
            "entrusted": "听到了对方的心事",
            "request_rejected": "借粮遭拒",
            "missed_deadline": "没能按期偿还",
            "debt_honored": "如期还清了这笔债",
            "aid_repaid": "那份人情得到了回报",
            "aid_unreturned": "到期也没等到回报",
        }[p["reason"]]
        response = "有些后悔" if p["feeling"] == "regret" else "仍然认同自己的选择"
        return f"{reason}。想起第{p['choice_tick']}回合的决定，{actor}{response}。"
    if kind == "entity.moved" and actor:
        return f"{actor}去了{p['to_location_id']}。"
    if kind == "social.interacted":
        return f"{actor}和{names[p['target_id']]}聊了聊。"
    if kind == "confidence.formed":
        return f"{actor}心里的事 · {p['text']}"
    if kind == "confidence.shared":
        return f"{actor}私下告诉{names[p['target_id']]} · {p['text']}"
    if kind == "bond.changed":
        changes = "，".join(
            f"{label}{p[key]:+d}"
            for key, label in (
                ("trust_delta", "信任"),
                ("affinity_delta", "亲近"),
                ("grievance_delta", "怨气"),
            )
            if p[key]
        )
        lead = {
            "work.awarded": "短工分配后，",
            "partnership.settled": "合伙结算后，",
        }.get(p.get("reason"), "")
        return f"{lead}{actor}对{names[p['other_id']]}的感受变了 · {changes}。"
    if kind.startswith("life."):
        verb = {
            "life.adopted": "想",
            "life.progressed": "正在努力",
            "life.fulfilled": "已经做到 · ",
            "life.reconsidered": "重新打算，想",
        }.get(kind, "")
        return f"{actor}{verb}{GOALS[p['kind']]}（{p['progress']}/{p['target']}）。"
    return ""


def describe(event: NarrativeEvent, names: dict[str, str]) -> str:
    """Describe observed actions only. Never infer a motive from the end state."""
    kind, p = event.event_type, event.payload
    if kind == "work.awarded":
        return work_award(p, names)
    if kind == "social.confronted":
        return f"{names[event.actor_id]}当面质问了{names[p['target_id']]}。"
    if (
        kind == "obligation.created"
        and p["kind"] == "resource_debt"
        and p["resource"] == "food"
    ):
        return f"{names[p['debtor_id']]}欠了{names[p['creditor_id']]}{p['quantity']}份粮，第{p['due_tick']}回合到期。"
    if (
        kind in {"social.request_resolved", "social.repaid", "social.helped"}
        and p.get("resource") == "food"
    ):
        person, target = names[event.actor_id], names[p["target_id"]]
        if kind == "social.request_resolved":
            if p["outcome"] == "accepted":
                return f"{person}开口求粮，{target}给了{p['quantity']}份。"
            return f"{person}向{target}求粮，被拒绝了。"
        verb = "还给" if kind == "social.repaid" else "主动分给"
        return f"{person}{verb}{target}{p['quantity']}份粮。"
    if "promised_id" not in p or "giver_id" not in p:
        return ""
    giver, friend = names[p["giver_id"]], names[p["promised_id"]]
    recipients = [names[key] for key in p["recipient_ids"]]
    if kind == "social.food_promised":
        return f"{giver}答应在第{p['due_tick']}回合分给{friend}一份粮。"
    if kind == "social.promise_kept":
        if len(recipients) > 1:
            return f"{giver}有了足够的余粮，给{'和'.join(recipients)}各分了一份。"
        return f"{giver}把约好的那份粮交到了{friend}手里。"
    if kind == "social.promise_broken":
        if recipients:
            return f"{giver}却把那份粮给了更急需的{recipients[0]}。{friend}空等了一场。"
        return f"{giver}得为自己留粮，没能兑现对{friend}的承诺。"
    if kind == "social.promise_disputed":
        return f"争执过后，{friend}仍没拿到答应给自己的那份粮。"
    if kind == "social.promise_mediated":
        return f"{names[event.actor_id]}拿出了自己的粮，分给{friend}一份。"
    if kind == "social.promise_repaired":
        return f"{giver}补上了欠{friend}的那份粮。"
    if kind == "social.promise_forgiven":
        return f"{friend}原谅了失约的{giver}。"
    if kind == "social.promise_lapsed":
        return f"{giver}和{friend}的分粮之约作罢。"
    return ""


def vary_cast(data: dict, trait, ties, goal=None) -> None:
    """Keep seeded identities and jobs when varying an unlisted resident."""
    original = WorldConfig.model_validate(data)
    names = [
        event.payload["components"]["identity"]["name"]
        for event in compile_bootstrap_events(original)
        if event.event_type == "entity.created" and event.payload["kind"] == "character"
    ]
    cast = data.setdefault("cast", [])
    cast.extend({"name": name} for name in names[len(cast) :])
    members = dict(zip(names, cast, strict=True))
    if goal:
        actor, aim = goal
        if actor not in members or aim not in GOALS:
            raise ValueError("请指定居民姓名，人生目标可选 " + "、".join(GOALS))
        members[actor]["life_goal"] = aim
    if trait:
        actor, key, value = trait
        if actor not in members or not value.isdecimal() or int(value) > 100:
            raise ValueError("请指定镇上居民的姓名和 0 到 100 的整数")
        members[actor].setdefault("personality", {})[key] = int(value)
    for source, target, raw in ties:
        score = int(raw)
        if (
            source not in members
            or target not in members
            or source == target
            or not -100 <= score <= 100
        ):
            raise ValueError("交情需要两位不同的居民和 -100 到 100 的整数")
        members[source].setdefault("relationships", {})[target] = score


def main() -> None:
    parser = argparse.ArgumentParser(description="临时创建一座镇，按人物见闻读故事。")
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).with_suffix(".json")
    )
    parser.add_argument(
        "--lives", action="store_true", help="为这次临时模拟开启人物人生"
    )
    parser.add_argument(
        "--inner-conflicts",
        action=argparse.BooleanOptionalAction,
        help="为这次临时模拟开启或关闭内心冲突，开启时同时启用人物人生",
    )
    parser.add_argument("--actor", help="视角人物姓名，默认为第一位主角")
    parser.add_argument("--ticks", type=int, default=5)
    parser.add_argument("--trait", nargs=3, metavar=("姓名", "性格", "分值"))
    parser.add_argument(
        "--goal", nargs=2, metavar=("姓名", "目标"), help="改动一位居民的初始人生目标"
    )
    parser.add_argument(
        "--tie",
        nargs=3,
        action="append",
        default=[],
        metavar=("姓名", "对方", "分值"),
        help="改变单向交情，可重复使用",
    )
    parser.add_argument(
        "--no-work-sites", action="store_true", help="这次模拟不提供短工"
    )
    parser.add_argument(
        "--no-partnerships", action="store_true", help="这次模拟关闭合伙经营"
    )
    args = parser.parse_args()
    if args.ticks < 1:
        parser.error("回合数须大于零")
    data = json.loads(args.config.read_text(encoding="utf-8"))
    if args.lives or args.inner_conflicts or args.goal:
        data["character_lives"] = True
    if args.inner_conflicts is not None:
        data["inner_conflicts"] = args.inner_conflicts
    if args.no_work_sites:
        data.pop("work_sites", None)
    if args.no_partnerships:
        data.pop("partnerships", None)
    if args.trait or args.tie or args.goal:
        try:
            vary_cast(data, args.trait, args.tie, args.goal)
        except ValueError as exc:
            parser.error(str(exc))
    config = WorldConfig.model_validate(data)
    viewpoint = args.actor or next(
        (m.name for m in config.cast if m.role == "protagonist"), None
    )
    with TemporaryDirectory() as root:
        town = WorldCatalog(root).create(config)
        with WorldRunner(town.database_path) as runner:
            initial = replay_world(runner.store.read("main"))
            names = {
                key: actor.components["identity"]["name"]
                for key, actor in initial.entities.items()
                if actor.kind == "character"
            }
            actor_id = next(
                (key for key, name in names.items() if name == viewpoint), None
            )
            if actor_id is None:
                parser.error("请用 --actor 指定镇上居民的姓名")
            runner.run(args.ticks)
            view = NarratorReadAPI(WorldInspector(runner.store)).context(
                perspective_actor_id=actor_id
            )
            print(f"《{config.name}》 · {viewpoint}所见 · 前{args.ticks}回合")
            lines = []
            for e in view.events:
                if e.event_type.startswith("partnership."):
                    line = partnership_record(e, names, actor_id)
                else:
                    line = describe(e, names)
                if not line and config.character_lives:
                    line = personal(e, names)
                if (
                    config.inner_conflicts
                    and e.event_type == "eat.resolved"
                    and e.payload["resource"] == "food"
                ):
                    line = f"{names[e.actor_id]}吃了{e.payload['quantity']}份粮。"
                if config.inner_conflicts and e.event_type == "obligation.defaulted":
                    line = f"{names[e.actor_id]}没能按时偿还欠{names[e.payload['creditor_id']]}的人情。"
                if line:
                    lines.append(f"第{e.tick}回合 [#{e.sequence}]  {line}")
            print("\n".join(lines) or "尚未目睹分粮之约或争执。")


if __name__ == "__main__":
    main()
