#!/usr/bin/env python3
"""只读核查 WorldOS 在 GitHub 上的任务关系与验收记录。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter


REPOSITORY = "yet-tang/worldos"
QUERY = """
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    issues(first: 20, after: $endCursor, orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        number title state stateReason
        milestone { title }
        labels(first: 100) { totalCount pageInfo { hasNextPage } nodes { name } }
        parent { ...IssueReference }
        subIssues(first: 100) { ...IssueReferences }
        blockedBy(first: 100) { ...IssueReferences }
        blocking(first: 100) { ...IssueReferences }
        comments(first: 100) {
          totalCount
          pageInfo { hasNextPage }
          nodes { body createdAt isMinimized author { login } }
        }
        timelineItems(first: 100, itemTypes: [REOPENED_EVENT]) {
          totalCount
          pageInfo { hasNextPage }
          nodes { ... on ReopenedEvent { createdAt } }
        }
      }
    }
  }
}
fragment IssueReference on Issue { number repository { nameWithOwner } }
fragment IssueReferences on IssueConnection {
  totalCount
  pageInfo { hasNextPage }
  nodes { ...IssueReference }
}
"""

OPEN_STATUSES = {
    "planned", "ready", "running", "blocked", "failed", "escalated",
    "local-tested", "review", "changes-requested", "acceptance",
}
STATUS_LINE = re.compile(r"STATUS\s*[:：]\s*(?:([A-Z0-9_-]+)(?=\s|$))?", re.I)
ACCEPTOR = re.compile(r"^(?:验收人|acceptor)(?=\s|[:：]|$)[\s:：]*", re.I)
EVIDENCE = re.compile(r"^(?:验收证据|验收依据|evidence)(?=\s|[:：。]|$)[\s:：。]*", re.I)
SCOPE_LINE = re.compile(r"^(?:范围|scope)(?=\s|[:：。]|$)", re.I)
PLACEHOLDERS = {"", "-", "待定", "待补", "待补充", "待填写", "无", "通过", "pass", "passed", "n/a", "tbd"}

# 审查记录契约。审查结论是结构化数据，不再只写在散文里。
REVIEW_BLOCK = re.compile(r"<!--\s*worldos-review-record:v1\s*\r?\n(.*?)-->", re.S)
SEVERITIES = {"P1", "P2", "P3"}
REVIEW_VERDICTS = {"PASS", "CHANGES_REQUESTED"}
FINDING_VERDICTS = {"accepted", "rejected", "duplicate", "invalid"}
SHA = re.compile(r"\A[0-9a-f]{7,40}\Z")
LOCATION = re.compile(r"\A(?:[^\s:]+:\d+|-)\Z")
REVIEW_FIELDS = {"reviewer", "reviewed_sha", "verdict"}
# 契约生效时刻。此前的验收不追溯，避免把历史卡判为缺失。
REVIEW_RECORD_SINCE = "2027-01-03T00:00:00Z"


class CheckError(ValueError):
    """The available GitHub data is insufficient for a reliable check."""


@dataclass(frozen=True)
class ReviewFinding:
    severity: str
    location: str
    summary: str
    verdict: str

    @property
    def accepted(self):
        return self.verdict == "accepted"


@dataclass(frozen=True)
class ReviewRecord:
    reviewer: str
    reviewed_sha: str
    verdict: str
    findings: tuple[ReviewFinding, ...]
    created_at: str

    @property
    def accepted_findings(self):
        return sum(1 for finding in self.findings if finding.accepted)

    @property
    def rejected_findings(self):
        return sum(1 for finding in self.findings if finding.verdict == "rejected")


@dataclass
class Issue:
    number: int
    title: str
    milestone: str
    state: str
    reason: str | None
    statuses: tuple[str, ...]
    parent: tuple[str, int] | None
    children: set[tuple[str, int]]
    prerequisites: set[tuple[str, int]]
    dependents: set[tuple[str, int]]
    comments: list[dict]
    latest_reopen: str


def complete_nodes(connection, location):
    nodes = connection["nodes"]
    if connection["pageInfo"]["hasNextPage"] or len(nodes) != connection["totalCount"]:
        raise CheckError(f"{location} 数据截断，无法核查")
    return nodes


def reference(node):
    return node["repository"]["nameWithOwner"].casefold(), node["number"]


def issue_from_node(node):
    number = node["number"]

    def relations(field):
        nodes = complete_nodes(node[field], f"#{number} {field}")
        refs = {reference(item) for item in nodes}
        if len(refs) != len(nodes):
            raise CheckError(f"#{number} {field} 返回重复关系")
        return refs

    labels = complete_nodes(node["labels"], f"#{number} 标签")
    statuses = tuple(sorted(
        label["name"].removeprefix("status:") for label in labels
        if label["name"].startswith("status:")
    ))
    comments = complete_nodes(node["comments"], f"#{number} 评论")
    reopens = complete_nodes(node["timelineItems"], f"#{number} 重开记录")
    return Issue(
        number, node["title"], (node["milestone"] or {}).get("title", ""),
        node["state"], node["stateReason"], statuses,
        reference(node["parent"]) if node["parent"] else None,
        relations("subIssues"), relations("blockedBy"), relations("blocking"), comments,
        max((event["createdAt"] for event in reopens), default=""),
    )


def read_issues(pages):
    if not isinstance(pages, list) or not pages:
        raise CheckError("GitHub 未返回 Issue 分页")
    issues = {}
    total = None
    cursors = set()
    for index, page in enumerate(pages):
        if page.get("errors"):
            raise CheckError("GitHub GraphQL 查询失败")
        repository = page["data"]["repository"]
        if repository is None or repository["nameWithOwner"].casefold() != REPOSITORY.casefold():
            raise CheckError(f"GitHub 未返回仓库 {REPOSITORY}")
        connection = repository["issues"]
        if total is None:
            total = connection["totalCount"]
        nodes = connection["nodes"]
        info = connection["pageInfo"]
        cursor = info["endCursor"]
        if (total != connection["totalCount"] or info["hasNextPage"] != (index < len(pages) - 1)
                or (nodes and (not cursor or cursor in cursors))
                or (not nodes and (info["hasNextPage"] or index))):
            raise CheckError("GitHub Issue 分页截断或在读取期间变化")
        cursors.add(cursor)
        for node in nodes:
            issue = issue_from_node(node)
            if issue.number in issues:
                raise CheckError(f"GitHub Issue 分页返回重复的 #{issue.number}")
            issues[issue.number] = issue
    if len(issues) != total:
        raise CheckError("GitHub Issue 分页截断，数量与仓库记录不符")
    return issues


def latest_status(comments):
    for comment in sorted(reversed(comments), key=lambda item: item["createdAt"], reverse=True):
        first_line = comment["body"].partition("\n")[0].strip()
        match = STATUS_LINE.match(first_line)
        if match:
            return (match[1] or "").upper(), comment
    return "", None


def has_value(text):
    value = text.strip().rstrip("。.!").strip().casefold()
    return value not in PLACEHOLDERS and re.fullmatch(r"\[[^\]]*\]", value) is None


def pass_evidence_at(issue):
    status, comment = latest_status(issue.comments)
    if (status != "PASSED" or comment["isMinimized"] or not comment["author"]
            or comment["createdAt"] <= issue.latest_reopen):
        return None
    fields = [
        line.strip(" #*_-\t").replace("**", "") for line in comment["body"].splitlines()[1:]
    ]
    acceptor = False
    evidence = False
    for index, line in enumerate(fields):
        if match := ACCEPTOR.match(line):
            acceptor |= has_value(line[match.end():])
        if match := EVIDENCE.match(line):
            value = line[match.end():].strip()
            if not value:
                value = next((following for following in fields[index + 1:] if following), "")
                if any(pattern.match(value) for pattern in (ACCEPTOR, EVIDENCE, STATUS_LINE, SCOPE_LINE)):
                    value = ""
            evidence |= has_value(value)
    return comment["createdAt"] if acceptor and evidence else None


def review_fields(block):
    """Parse the hidden record block. Every line is `key: value`; unknown keys are errors."""
    scalar = {}
    raw_findings = []
    for line in block.splitlines():
        line = line.strip()
        if not line:
            continue
        key, separator, value = line.partition(":")
        if not separator:
            raise CheckError(f"审查记录行缺少冒号：{line}")
        key = key.strip().casefold()
        value = value.strip()
        if key == "finding":
            raw_findings.append(value)
        elif key in REVIEW_FIELDS:
            if key in scalar:
                raise CheckError(f"审查记录字段重复：{key}")
            scalar[key] = value
        else:
            raise CheckError(f"审查记录含未知字段：{key}")
    return scalar, raw_findings


def parse_review_record(body, created_at):
    match = REVIEW_BLOCK.search(body)
    if not match:
        return None
    scalar, raw_findings = review_fields(match.group(1))
    reviewer = scalar.get("reviewer", "")
    if not reviewer:
        raise CheckError("审查记录缺少 reviewer")
    sha = scalar.get("reviewed_sha", "")
    if not SHA.match(sha):
        raise CheckError("审查记录 reviewed_sha 不是合法提交号")
    verdict = scalar.get("verdict", "").upper()
    if verdict not in REVIEW_VERDICTS:
        raise CheckError("审查记录 verdict 必须是 PASS 或 CHANGES_REQUESTED")
    findings = []
    for raw in raw_findings:
        parts = [part.strip() for part in raw.split("|")]
        if len(parts) != 4:
            raise CheckError("审查发现必须四段：严重度 | 位置 | 说明 | 裁定")
        severity, location, summary, finding_verdict = parts
        severity = severity.upper()
        if severity not in SEVERITIES:
            raise CheckError(f"审查发现严重度非法：{severity}")
        if not LOCATION.match(location):
            raise CheckError(f"审查发现位置必须是 路径:行 或 -：{location}")
        if not summary:
            raise CheckError("审查发现缺少说明")
        if finding_verdict.casefold() not in FINDING_VERDICTS:
            raise CheckError(f"审查发现裁定非法：{finding_verdict}")
        findings.append(ReviewFinding(severity, location, summary, finding_verdict.casefold()))
    record = ReviewRecord(reviewer, sha, verdict, tuple(findings), created_at)
    if record.verdict == "PASS" and record.accepted_findings:
        raise CheckError("verdict 为 PASS 却含 accepted 发现")
    return record


def review_records(issue):
    """Return (records, problems). A malformed block is reported, never silently skipped."""
    records = []
    problems = []
    for comment in issue.comments:
        if comment["isMinimized"] or not comment["author"]:
            continue
        try:
            record = parse_review_record(comment["body"], comment["createdAt"])
        except CheckError as error:
            problems.append(f"#{issue.number} 审查记录无效：{error}")
            continue
        if record is not None:
            records.append(record)
    return records, problems


def latest_review_record(records):
    return max(records, key=lambda record: record.created_at, default=None)


def check_project(issues):
    errors = []
    repo = REPOSITORY.casefold()
    scoped = set()
    queue = [
        number for number, issue in sorted(issues.items())
        if issue.state == "OPEN" or re.match(r"^\[WOS(?:-|\])", issue.title)
        or re.match(r"^G\d+(?!\d)(?:\b|\s|·)", issue.milestone)
    ]
    # Include historical tasks when current work relies on their result.
    while queue:
        number = queue.pop()
        if number in scoped:
            continue
        scoped.add(number)
        issue = issues[number]
        queue.extend(
            related for owner, related in issue.children | issue.prerequisites
            if owner == repo and related in issues
        )

    def check_link(issue, relation, ref, inverse):
        owner, number = ref
        if issue.number not in scoped and (owner != repo or number not in scoped):
            return
        if owner != repo or number not in issues:
            name = f"#{number}" if owner == repo else f"{owner}#{number}"
            errors.append(f"#{issue.number} 缺失或无法核对{relation} {name}")
        elif not inverse(issues[number]):
            errors.append(f"#{issue.number} 与 #{number} 的{relation}关系缺少反向记录")

    declared_passed = {}
    graph = TopologicalSorter()
    for number, issue in sorted(issues.items()):
        this = repo, number
        for ref in sorted(issue.prerequisites):
            check_link(issue, "前置", ref, lambda other: this in other.dependents)
        for ref in sorted(issue.dependents):
            check_link(issue, "下游", ref, lambda other: this in other.prerequisites)
        for ref in sorted(issue.children):
            check_link(issue, "子任务", ref, lambda other: other.parent == this)
        if issue.parent:
            check_link(issue, "父任务", issue.parent, lambda other: this in other.children)

        if number not in scoped:
            continue
        records, record_problems = review_records(issue)
        errors.extend(record_problems)
        # Both edges constrain completion, but only explicit prerequisites constrain starting.
        requirements = issue.prerequisites | issue.children
        graph.add(number, *(other for owner, other in sorted(requirements)
                            if owner == repo and other in scoped))
        if len(issue.statuses) != 1:
            errors.append(f"#{number} 必须恰有一个 status:* 标签，当前 {len(issue.statuses)} 个")
            continue
        status = issue.statuses[0]
        if issue.state == "OPEN" and status in OPEN_STATUSES:
            if status in {"ready", "running"}:
                recorded_status, record = latest_status(issue.comments)
                if record and recorded_status.casefold().replace("_", "-") != status:
                    diagnostic = f"STATUS: {recorded_status}" if recorded_status else "无有效状态的 STATUS"
                    errors.append(
                        f"#{number} status:{status} 与最新 {diagnostic} 评论冲突"
                    )
            continue
        if issue.state == "CLOSED":
            if status == "cancelled" and issue.reason in {"NOT_PLANNED", "DUPLICATE"}:
                continue
            if status == "passed" and issue.reason == "COMPLETED":
                if approved_at := pass_evidence_at(issue):
                    declared_passed[number] = approved_at
                    latest = latest_review_record(records)
                    if approved_at >= REVIEW_RECORD_SINCE and latest is None:
                        errors.append(
                            f"#{number} 验收在审查记录契约生效后，但缺少结构化审查记录"
                        )
                    elif latest is not None and latest.verdict == "CHANGES_REQUESTED":
                        errors.append(
                            f"#{number} 已验收，但最新审查记录仍为 CHANGES_REQUESTED"
                        )
                else:
                    errors.append(f"#{number} 最新 STATUS: PASSED 验收记录缺失或无效，需验收人和证据")
                continue
        state = f"{issue.state}/{issue.reason}" if issue.reason else issue.state
        errors.append(f"#{number} GitHub 状态 {state} 与 status:{status} 不一致")

    try:
        order = list(graph.static_order())
    except CycleError as error:
        cycle = " → ".join(f"#{number}" for number in error.args[1])
        errors.append(f"任务关系存在环：{cycle}")
        return len(scoped), errors

    # Store a revalidation time only when a real reopen affected the acceptance chain.
    passed = {}
    for number in order:
        issue = issues[number]
        unavailable = [
            f"#{other}" for owner, other in sorted(issue.prerequisites)
            if (owner, other) not in passed
        ]
        if number in declared_passed:
            approved_at = declared_passed[number]
            unfinished = [
                f"#{other}" for owner, other in sorted(issue.children)
                if (owner, other) not in passed
            ]
            if unfinished:
                errors.append(f"#{number} 父任务提前完成，子任务未正式通过：{', '.join(unfinished)}")
            if unavailable:
                errors.append(f"#{number} 提前完成，前置未正式通过：{', '.join(unavailable)}")
            revalidated = {
                ref: passed[ref] for ref in issue.prerequisites | issue.children
                if passed.get(ref)
            }
            stale = [
                f"#{other}" for (_, other), date in sorted(revalidated.items())
                if approved_at <= date
            ]
            if stale:
                errors.append(f"#{number} 在 {', '.join(stale)} 重验后未重新验收")
            if not unfinished and not unavailable and not stale:
                passed[(repo, number)] = approved_at if issue.latest_reopen or revalidated else ""
        elif issue.statuses in {("ready",), ("running",)} and unavailable:
            errors.append(
                f"#{number} 已进入 status:{issue.statuses[0]}，前置未正式通过："
                f"{', '.join(unavailable)}"
            )
    return len(scoped), errors


def review_report(issues):
    """Summarize recorded reviews so yield and error rate are computable, not guessable."""
    lines = []
    problems = []
    totals = {}
    cards = 0
    awaiting = []
    for number, issue in sorted(issues.items()):
        records, record_problems = review_records(issue)
        problems.extend(record_problems)
        if not records:
            if issue.state == "OPEN" and issue.statuses in {("review",), ("changes_requested",)}:
                awaiting.append(f"#{number}")
            continue
        cards += 1
        for record in records:
            bucket = totals.setdefault(
                record.reviewer,
                {"reviews": 0, "P1": 0, "P2": 0, "P3": 0, "accepted": 0, "rejected": 0},
            )
            bucket["reviews"] += 1
            for finding in record.findings:
                bucket[finding.severity] += 1
                if finding.accepted:
                    bucket["accepted"] += 1
                elif finding.verdict == "rejected":
                    bucket["rejected"] += 1
    lines.append(f"审查记录汇总：{cards} 张卡带记录，{sum(b['reviews'] for b in totals.values())} 次审查")
    if totals:
        lines.append("")
        lines.append("| 审查者 | 审查次数 | P1 | P2 | P3 | 采纳 | 驳回 | 误报率 |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for reviewer, bucket in sorted(totals.items()):
            judged = bucket["accepted"] + bucket["rejected"]
            rate = f"{bucket['rejected'] / judged:.0%}" if judged else "-"
            lines.append(
                f"| {reviewer} | {bucket['reviews']} | {bucket['P1']} | {bucket['P2']} "
                f"| {bucket['P3']} | {bucket['accepted']} | {bucket['rejected']} | {rate} |"
            )
    lines.append("")
    lines.append("误报率 = 驳回 / (采纳 + 驳回)。未经裁定的发现不计入分母。")
    if awaiting:
        lines.append(f"审查进行中、尚无记录：{', '.join(awaiting)}")
    for problem in problems:
        lines.append(problem)
    return "\n".join(lines)


def main():
    owner, name = REPOSITORY.split("/")
    report = "--report" in sys.argv[1:]
    try:
        result = subprocess.run(
            ["gh", "api", "graphql", "--paginate", "--slurp",
             "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"],
            check=True, capture_output=True, text=True, timeout=60,
        )
        issues = read_issues(json.loads(result.stdout))
        if report:
            print(review_report(issues))
            return 0
        count, errors = check_project(issues)
    except FileNotFoundError:
        print("核查失败：找不到 GitHub CLI（gh）", file=sys.stderr)
        return 1
    except OSError:
        print("核查失败：无法运行 GitHub CLI（gh）", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"核查失败：GitHub 查询失败（gh 退出码 {error.returncode}）", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("核查失败：GitHub 查询超时", file=sys.stderr)
        return 1
    except CheckError as error:
        print(f"核查失败：{error}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError, ValueError):
        print("核查失败：GitHub 返回不完整或无法解析的数据", file=sys.stderr)
        return 1

    if errors:
        print(f"核查发现 {len(errors)} 项问题（共检查 {count} 张任务卡）", file=sys.stderr)
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"核查通过：{count} 张任务卡的原生关系与状态一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
