import json
import runpy
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_project.py"
checker = SimpleNamespace(**runpy.run_path(str(SCRIPT)))

REPO = "yet-tang/worldos"
APPROVAL = (
    "STATUS: PASSED\n\n验收人 WorldOS 主控。\n\n"
    "验收依据。基线 231575d，python -m pytest 12 passed。"
)


def connection(nodes, *, total=None, more=False, cursor=None):
    return {
        "nodes": nodes,
        "totalCount": len(nodes) if total is None else total,
        "pageInfo": {"hasNextPage": more, "endCursor": cursor},
    }


def ref(number, repo=REPO):
    return {"number": number, "repository": {"nameWithOwner": repo}}


def comment(body, *, date="2026-12-30T10:30:00Z", author="reviewer", minimized=False):
    return {
        "body": body, "createdAt": date, "isMinimized": minimized,
        "author": {"login": author} if author else None,
    }


def issue(number, *statuses, title="Ordinary issue", milestone=None, state="OPEN",
          reason=None, parent=None, children=(), before=(), after=(), comments=(), reopens=()):
    return {
        "number": number, "title": title, "state": state, "stateReason": reason,
        "milestone": {"title": milestone} if milestone else None,
        "labels": connection([{"name": f"status:{status}"} for status in statuses]),
        "parent": ref(parent) if parent else None,
        "subIssues": connection([ref(child) for child in children]),
        "blockedBy": connection([ref(dependency) for dependency in before]),
        "blocking": connection([ref(dependent) for dependent in after]),
        "comments": connection(list(comments)),
        "timelineItems": connection([{"createdAt": date} for date in reopens]),
    }


def page(*issues, total=None, more=False, cursor="last"):
    return {"data": {"repository": {
        "nameWithOwner": REPO,
        "issues": connection(list(issues), total=total, more=more, cursor=cursor),
    }}}


def check(*issues):
    return checker.check_project(checker.read_issues([page(*issues)]))


def test_live_scope_accepts_review_and_metadata_only_parent():
    issues = [
        issue(1, "passed", title="[WOS-PM-DESIGN] plan", state="CLOSED",
              reason="COMPLETED", after=[3], comments=[comment(APPROVAL)]),
        issue(2, "running", title="[WOS-PM] umbrella", children=[3, 4]),
        issue(3, "running", parent=2, before=[1], after=[4]),
        issue(4, "review", parent=2, before=[3]),
        issue(5, "ready", "running", "passed", state="CLOSED", reason="COMPLETED"),
        issue(6, "cancelled", state="CLOSED", reason="NOT_PLANNED", milestone="G1 · 行为验收"),
    ]
    assert check(*issues) == (5, [])


@pytest.mark.parametrize("status", ["planned", "acceptance", "escalated"])
def test_open_planning_acceptance_and_escalation_statuses_are_valid(status):
    assert check(issue(1, status)) == (1, [])


@pytest.mark.parametrize("status", ["ready", "running"])
def test_open_dependency_stops_ready_or_running_leaf(status):
    _, errors = check(issue(1, status, before=[2]), issue(2, "review", after=[1]))
    assert errors == [f"#1 已进入 status:{status}，前置未正式通过：#2"]


@pytest.mark.parametrize("status", ["ready", "running"])
def test_latest_conflicting_status_stops_active_issue(status):
    _, errors = check(issue(1, status, comments=[
        comment(f"STATUS: {status.upper()}", date="2026-12-30T10:00:00Z"),
        comment("STATUS: BLOCKED\n\nSTOP"),
        comment("请补一份材料。", date="2026-12-30T11:00:00Z"),
    ]))
    assert errors == [f"#1 status:{status} 与最新 STATUS: BLOCKED 评论冲突"]


def test_ordinary_discussion_does_not_override_latest_status():
    assert check(issue(1, "running", comments=[
        comment("STATUS: BLOCKED", date="2026-12-30T10:00:00Z"),
        comment("STATUS: RUNNING"),
        comment("讨论。\nSTATUS: BLOCKED 是之前的情况。", date="2026-12-30T11:00:00Z"),
    ])) == (1, [])


def test_closed_cancelled_check_is_valid_but_does_not_release():
    _, errors = check(
        issue(1, "ready", before=[2]),
        issue(2, "cancelled", state="CLOSED", reason="NOT_PLANNED", after=[1],
              comments=[comment(APPROVAL)]),
    )
    assert errors == ["#1 已进入 status:ready，前置未正式通过：#2"]


@pytest.mark.parametrize("prerequisite", [
    issue(2, "passed", after=[1], comments=[comment(APPROVAL)], reason="REOPENED"),
    issue(2, "passed", after=[1], state="CLOSED", reason="NOT_PLANNED", comments=[comment(APPROVAL)]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED",
          comments=[comment(APPROVAL)], reopens=["2026-12-30T11:30:00Z"]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED",
          comments=[comment(APPROVAL), comment("STATUS: CHANGES_REQUESTED", date="2026-12-30T11:30:00Z")]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment(APPROVAL, minimized=True),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment("STATUS: PASSED\n验收人：Ada\n证据稍后补"),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment("STATUS: PASSED\n验收人：Ada\n验收证据：待补。"),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment("STATUS: PASSED\n验收人：Ada\n验收依据：\n验收证据：待补"),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment("STATUS: PASSED\n验收证据：12 passed"),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment("STATUS: PASSED\n验收人 [独立验收者及职责]\n验收依据 [提交或镜像、测试命令和结果]"),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment("STATUS: PASSED\n验收人 Ada\n## 验收依据\n范围 已经覆盖"),
    ]),
    issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
        comment(APPROVAL, author=None),
    ]),
], ids=[
    "open-reopened", "wrong-close-reason", "stale-approval-after-reopen", "later-status",
    "minimized-approval", "missing-evidence", "placeholder-evidence", "adjacent-placeholder",
    "missing-acceptor",
    "unfilled-template", "scope-is-not-evidence", "deleted-author",
])
def test_historical_prerequisites_still_require_formal_pass(prerequisite):
    n, errors = check(issue(1, "running", before=[2]), prerequisite)
    assert n == 2
    assert any(error.startswith("#2 ") for error in errors)
    assert "#1 已进入 status:running，前置未正式通过：#2" in errors


def test_acceptance_after_reopening_uses_latest_status_comment():
    _, errors = check(
        issue(1, "running", before=[2]),
        issue(2, "passed", after=[1], state="CLOSED", reason="COMPLETED", comments=[
            comment("STATUS: RUNNING", date="2026-12-30T10:10:00Z"),
            comment("STATUS: PASSED\n- **验收人：** Ada\n验收依据：\n## 验收证据\n- 12 tests passed"),
            comment("讨论已归档。", date="2026-12-30T11:00:00Z"),
        ], reopens=["2026-12-30T10:00:00Z"]),
    )
    assert errors == []


@pytest.mark.parametrize("as_child", [False, True])
@pytest.mark.parametrize("new_approval", [False, True])
def test_reopened_ancestor_requires_fresh_acceptance_before_downstream_can_start(as_child, new_approval):
    _, errors = check(
        issue(1, "ready", before=[2]),
        issue(2, "passed", state="CLOSED", reason="COMPLETED", after=[1],
              children=[3] if as_child else [], before=[] if as_child else [3], comments=[
                  comment(APPROVAL, date="2026-12-30T11:00:00Z" if new_approval else "2026-12-28T11:00:00Z")
              ]),
        issue(3, "passed", state="CLOSED", reason="COMPLETED", parent=2 if as_child else None,
              after=[] if as_child else [2], reopens=["2026-12-29T11:00:00Z"], comments=[
                  comment(APPROVAL),
                  comment("补充一条非验收讨论。", date="2026-12-30T12:00:00Z"),
              ]),
    )
    assert errors == ([] if new_approval else [
        "#2 在 #3 重验后未重新验收",
        "#1 已进入 status:ready，前置未正式通过：#2",
    ])


def test_revalidation_propagates_across_multiple_passed_tasks():
    _, errors = check(
        issue(1, "running", before=[2]),
        issue(2, "passed", state="CLOSED", reason="COMPLETED", before=[3], after=[1],
              comments=[comment(APPROVAL, date="2026-12-30T11:00:00Z")]),
        issue(3, "passed", state="CLOSED", reason="COMPLETED", before=[4], after=[2],
              comments=[comment(APPROVAL, date="2026-12-30T12:00:00Z")]),
        issue(4, "passed", state="CLOSED", reason="COMPLETED", after=[3],
              comments=[comment(APPROVAL)], reopens=["2026-12-29T11:00:00Z"]),
    )
    assert errors == [
        "#2 在 #3 重验后未重新验收",
        "#1 已进入 status:running，前置未正式通过：#2",
    ]


def test_later_approval_comment_without_reopening_does_not_invalidate_dependent():
    assert check(
        issue(1, "ready", before=[2]),
        issue(2, "passed", state="CLOSED", reason="COMPLETED", before=[3], after=[1],
              comments=[comment(APPROVAL, date="2026-12-29T11:00:00Z")]),
        issue(3, "passed", state="CLOSED", reason="COMPLETED", after=[2],
              comments=[comment(APPROVAL, date="2026-12-28T11:00:00Z"), comment(APPROVAL)]),
    ) == (3, [])


def test_mixed_completion_cycle_and_plain_dependency_cycle_are_rejected():
    _, mixed = check(issue(1, "running", children=[2], after=[2]),
                     issue(2, "review", parent=1, before=[1]))
    _, plain = check(issue(1, "review", before=[2], after=[2]),
                     issue(2, "review", before=[1], after=[1]))
    for errors in (mixed, plain):
        assert len(errors) == 1
        assert all(fragment in errors[0] for fragment in ("存在环", "#1", "#2"))


def test_parent_cannot_pass_while_child_has_not_formally_passed():
    _, errors = check(
        issue(1, "passed", title="[WOS-PM] umbrella", children=[2], after=[3],
              state="CLOSED", reason="COMPLETED", comments=[comment(APPROVAL)]),
        issue(2, "review", parent=1),
        issue(3, "running", before=[1]),
    )
    assert errors == [
        "#1 父任务提前完成，子任务未正式通过：#2",
        "#3 已进入 status:running，前置未正式通过：#1",
    ]


def test_passed_depender_cannot_release_while_its_prerequisite_is_still_in_review():
    _, errors = check(
        issue(1, "review", after=[2]),
        issue(2, "passed", state="CLOSED", reason="COMPLETED", before=[1], after=[3],
              comments=[comment(APPROVAL)]),
        issue(3, "ready", before=[2]),
    )
    assert errors == [
        "#2 提前完成，前置未正式通过：#1",
        "#3 已进入 status:ready，前置未正式通过：#2",
    ]


def test_missing_or_one_sided_links_and_status_labels_are_reported():
    _, errors = check(
        issue(1, "review", "ready", before=[3], children=[2]),
        issue(2),
    )
    assert errors == [
        "#1 缺失或无法核对前置 #3",
        "#1 与 #2 的子任务关系缺少反向记录",
        "#1 必须恰有一个 status:* 标签，当前 2 个",
        "#2 必须恰有一个 status:* 标签，当前 0 个",
    ]


def test_legacy_reverse_link_to_active_issue_cannot_be_silently_ignored():
    n, errors = check(
        issue(1, "ready"),
        issue(2, "ready", "running", state="CLOSED", reason="COMPLETED", after=[1]),
    )
    assert n == 1
    assert errors == ["#2 与 #1 的下游关系缺少反向记录"]


def test_cross_repository_dependency_is_not_confused_with_same_issue_number():
    dependent = issue(1, "review")
    dependent["blockedBy"] = connection([ref(2, "other/repo")])
    _, errors = check(dependent, issue(2, "running"))
    assert errors == ["#1 缺失或无法核对前置 other/repo#2"]


def test_issue_pagination_accepts_complete_result_and_rejects_truncation():
    first = page(issue(1, "review"), total=2, more=True, cursor="first")
    second = page(issue(2, "running"), total=2)
    assert sorted(checker.read_issues([first, second])) == [1, 2]
    with pytest.raises(checker.CheckError, match="截断"):
        checker.read_issues([first])
    with pytest.raises(checker.CheckError, match="重复"):
        checker.read_issues([first, page(issue(1, "review"), total=2)])
    with pytest.raises(checker.CheckError, match="截断"):
        checker.read_issues([page(issue(1, "review"), total=2)])


@pytest.mark.parametrize("field", ["labels", "blockedBy", "blocking", "subIssues", "comments", "timelineItems"])
def test_nested_connection_never_silently_truncates(field):
    selected = issue(1, "review")
    selected[field] = connection([], total=1, more=True)
    with pytest.raises(checker.CheckError, match="截断"):
        check(selected)


def test_cli_queries_gh_read_only_and_reports_success(monkeypatch, capsys):
    def run(args, **options):
        assert args[:5] == ["gh", "api", "graphql", "--paginate", "--slurp"]
        assert "query(" in args[6]
        assert "mutation" not in args[6]
        assert options["check"]
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps([page(issue(1, "review"))]))

    monkeypatch.setattr(checker.subprocess, "run", run)
    assert checker.main() == 0
    assert "核查通过：1 张" in capsys.readouterr().out


def test_cli_reports_github_failure_without_emitting_server_payload(monkeypatch, capsys):
    def run(args, **options):
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps([{"errors": [{"message": "server detail"}]}])
        )

    monkeypatch.setattr(checker.subprocess, "run", run)
    assert checker.main() == 1
    captured = capsys.readouterr()
    assert "GraphQL 查询失败" in captured.err
    assert "server detail" not in captured.err


RECORD = """<!-- worldos-review-record:v1
reviewer: architect
reviewed_sha: 85a1920c38f8fe4fbc1bb213597dc7fe66eebe82
verdict: {verdict}
{finding}-->
"""


def record(*, verdict="PASS", findings=(), reviewer="architect",
           sha="85a1920c38f8fe4fbc1bb213597dc7fe66eebe82", raw=None, date="2027-01-04T10:00:00Z"):
    body = raw if raw is not None else RECORD.format(
        verdict=verdict,
        finding="".join(f"finding: {line}\n" for line in findings),
    ).replace("reviewer: architect", f"reviewer: {reviewer}", 1)
    return comment(body, date=date)


def passed_card(*, comments):
    approval = comment(APPROVAL, date="2027-01-04T09:00:00Z")
    return issue(1, "passed", title="[WOS-PM-DESIGN] plan", state="CLOSED",
                 reason="COMPLETED", comments=[approval, *comments])


def test_review_record_parses_findings_and_verdict():
    parsed = checker.parse_review_record(record(
        verdict="CHANGES_REQUESTED",
        findings=["P1 | src/a.py:12 | 指纹含预览上限 | accepted",
                  "P3 | - | 命名不一致 | rejected"],
    )["body"], "2027-01-04T10:00:00Z")
    assert parsed.reviewer == "architect"
    assert parsed.verdict == "CHANGES_REQUESTED"
    assert parsed.accepted_findings == 1
    assert parsed.rejected_findings == 1
    assert parsed.findings[0].location == "src/a.py:12"


def test_review_record_allows_pass_with_no_findings():
    parsed = checker.parse_review_record(record()["body"], "2027-01-04T10:00:00Z")
    assert parsed.verdict == "PASS" and parsed.findings == ()


@pytest.mark.parametrize("raw, message", [
    (RECORD.format(verdict="PASS", finding="finding: P1 | src/a.py:1 | x | accepted\n"), "accepted 发现"),
    (RECORD.format(verdict="LGTM", finding=""), "verdict"),
    (RECORD.format(verdict="PASS", finding="finding: P9 | src/a.py:1 | x | accepted\n"), "严重度"),
    (RECORD.format(verdict="PASS", finding="finding: P1 | src/a.py | x | accepted\n"), "位置"),
    (RECORD.format(verdict="PASS", finding="finding: P1 | src/a.py:1 | x\n"), "四段"),
    (RECORD.format(verdict="PASS", finding="finding: P1 | src/a.py:1 | x | maybe\n"), "裁定"),
    (RECORD.format(verdict="PASS", finding="finding: P1 | src/a.py:1 |  | accepted\n"), "说明"),
    ("<!-- worldos-review-record:v1\nreviewed_sha: 85a1920c\nverdict: PASS\n-->", "reviewer"),
    ("<!-- worldos-review-record:v1\nreviewer: a\nreviewed_sha: zzz\nverdict: PASS\n-->", "提交号"),
    ("<!-- worldos-review-record:v1\nreviewer: a\nreviewed_sha: 85a1920c\nverdict: PASS\nextra: 1\n-->", "未知字段"),
    ("<!-- worldos-review-record:v1\nreviewer: a\nreviewer: b\nreviewed_sha: 85a1920c\nverdict: PASS\n-->", "重复"),
])
def test_malformed_review_records_are_rejected(raw, message):
    with pytest.raises(checker.CheckError, match=message):
        checker.parse_review_record(raw, "2027-01-04T10:00:00Z")


def test_comment_without_block_yields_no_record():
    assert checker.parse_review_record("STATUS: REVIEW\n\n随便写的结论", "2027-01-04T10:00:00Z") is None


def test_minimized_review_record_is_ignored():
    hidden = record()
    hidden["isMinimized"] = True
    assert check(*[passed_card(comments=[hidden])]) == (1, ["#1 验收在审查记录契约生效后，但缺少结构化审查记录"])


def test_acceptance_after_contract_requires_a_record():
    assert check(*[passed_card(comments=[])]) == (
        1, ["#1 验收在审查记录契约生效后，但缺少结构化审查记录"]
    )


def test_acceptance_with_clean_record_passes():
    assert check(*[passed_card(comments=[record()])]) == (1, [])


def test_acceptance_before_contract_is_grandfathered():
    early = comment(APPROVAL, date="2026-12-30T10:30:00Z")
    card = issue(1, "passed", title="[WOS-PM-DESIGN] plan", state="CLOSED",
                 reason="COMPLETED", comments=[early])
    assert check(*[card]) == (1, [])


def test_acceptance_cannot_rest_on_unresolved_review():
    assert check(*[passed_card(comments=[record(
        verdict="CHANGES_REQUESTED",
        findings=["P1 | src/a.py:1 | x | accepted"],
    )])]) == (1, ["#1 已验收，但最新审查记录仍为 CHANGES_REQUESTED"])


def test_malformed_record_is_reported_even_when_otherwise_passing():
    broken = comment("<!-- worldos-review-record:v1\nverdict: PASS\n-->", date="2027-01-04T10:00:00Z")
    count, errors = check(*[passed_card(comments=[broken])])
    assert count == 1
    assert any("审查记录无效" in error for error in errors)


def test_review_report_counts_findings_and_error_rate():
    a = issue(1, "passed", title="[WOS-PM-DESIGN] a", state="CLOSED", reason="COMPLETED",
              comments=[comment(APPROVAL), record(
                  verdict="CHANGES_REQUESTED",
                  findings=["P1 | src/a.py:1 | x | accepted", "P2 | src/b.py:2 | y | rejected"])])
    b = issue(2, "review", title="[WOS-PM] pending")
    summary = checker.review_report(checker.read_issues([page(a, b)]))
    assert "| architect | 1 | 1 | 1 | 0 | 1 | 1 | 50% |" in summary
    assert "审查进行中、尚无记录：#2" in summary
