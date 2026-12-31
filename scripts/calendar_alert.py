"""Keep one owner-assigned GitHub issue per calendar incident. Never copy job logs."""
import json
import os
import re
import subprocess
from pathlib import Path

SYNC = ".github/workflows/sync-calendar.yml"
API_CHECK = "Compare live app API with the published calendar"
SAFETY_CHECK = "Verify live app API matches safety-window calendar"
DISCOVERY = "Discover and validate official notice or select confirmed calendar"
FORECAST_COMMIT = "Commit predictions only"
PHASES = {
    DISCOVERY: "查找或核验财政部公告",
    "Check both mirrors, real draws and SDK contracts": "校验日历与镜像",
    "Check CloudBase for conflicting issues before publishing": "检查云端期号冲突",
    "Publish only the verified closures and two calendar paths": "提交正式日历",
    "Insert missing calendar entries and compare database readback": "同步或回读腾讯云",
    API_CHECK: "核对 App 接口",
    "Generate pre-Spring-Festival safety window (Jan 1–15)": "生成春节前安全期日历",
    "Test calendar rules and safety window": "测试安全期日历规则",
    "Check CloudBase for conflicting issues before safety-window sync": "检查安全期云端冲突",
    "Publish only the safety-window calendar mirrors": "提交安全期日历镜像",
    "Insert safety-window calendar entries into CloudBase": "同步安全期到腾讯云",
    SAFETY_CHECK: "核对安全期 App 接口",
    "Test calendar rules": "测试预测规则",
    "Forecast the missing notice year": "获取节假日或生成预测",
    FORECAST_COMMIT: "提交预测",
}


def api(path, method="GET", **payload):
    cmd = ["gh", "api", "--method", method, path]
    if payload:
        cmd.extend(["--input", "-"])
    result = subprocess.run(cmd, input=json.dumps(payload) if payload else None,
                            check=True, text=True, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def scope(run):
    if run["path"] != SYNC:
        raise ValueError("Unexpected workflow")
    # A manual repair of an old year cannot resolve an automatic publication failure.
    title = run["display_title"]
    if title.startswith("Resync calendar "):
        year = title.removeprefix("Resync calendar ")
        if re.fullmatch("[0-9]{4}", year):
            return f"resync-{year}", f"{year} 年手动补同步"
        return "resync-invalid", "手动补同步"
    return "official", "财政部公告与正式日历同步"


def open_alert(repo, marker):
    page = 1
    while True:
        issues = api(f"repos/{repo}/issues?creator=github-actions%5Bbot%5D&state=open&per_page=100&page={page}")
        for issue in issues:
            if ("pull_request" not in issue and issue["user"]["login"] == "github-actions[bot]"
                    and (issue["body"] or "").startswith(marker)):
                return issue
        if len(issues) < 100:
            return None
        page += 1


def notify(repo, run):
    key, label = scope(run)
    marker = f"<!-- lottery-calendar:{key} -->"
    owner = repo.split("/")[0]
    status = run["conclusion"]
    if status not in {"success", "failure", "timed_out", "startup_failure", "action_required", "cancelled"}:
        return "ignored"
    issue = open_alert(repo, marker)
    if status == "success" and not issue:
        return "healthy"
    run_id, attempt = int(run["id"]), int(run["run_attempt"])
    link = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    try:
        jobs = api(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs")["jobs"]
        steps = [s for job in jobs for s in job.get("steps", [])]
    except subprocess.CalledProcessError:
        if status == "success":
            raise
        jobs = []
        steps = []  # The issue should still be sent if step details are unavailable.
    if status == "success":
        if not any(
                s["name"] == API_CHECK and s["conclusion"] == "success" for s in steps):
            return "waiting"
        api(f"repos/{repo}/issues/{issue['number']}", "PATCH", state="closed",
            state_reason="completed", body=issue["body"] + f"\n\n已恢复。[查看通过的运行]({link})")
        return "closed"

    failures = [s["name"] for s in steps if s["conclusion"] in {"failure", "cancelled", "timed_out"}]
    failed = DISCOVERY if DISCOVERY in failures else next(iter(failures), "")
    phase = PHASES.get(failed, "工作流未正常完成")
    detail = f"**{label}** 未完成。\n\n- 环节为{phase}\n- GitHub 状态为 `{status}`\n- [查看本次运行]({link})"
    if key == "official" and failed == DISCOVERY:
        detail += "\n\n请核对[财政部公告栏](https://zhs.mof.gov.cn/zhengcefabu/)。本次未发布正式全年日历。"
        if any(s["name"] == SAFETY_CHECK and s["conclusion"] == "success" for s in steps):
            detail += "已同步 1 月 1 日–15 日安全期日历至 GitHub 与腾讯云，保障元旦至 1 月中旬不断档（正式公告发布后自动替换并失效）。"
        elif (any(s["name"] == SAFETY_CHECK for s in steps)
              or any("safety" in (job.get("name") or "").lower()
                     and job.get("conclusion") not in {None, "skipped"} for job in jobs)):
            detail += "安全期日历同步未完成，跨年 1 月初可能断档，请尽快检查。"
        if any(s["name"] == FORECAST_COMMIT and s["conclusion"] == "success" for s in steps):
            detail += f"[同年预测稿](https://github.com/{repo}/tree/main/forecasts)已生成或保持不变，未同步到腾讯云。"
        elif (any(s["name"] == FORECAST_COMMIT for s in steps)
              or any("forecast" in (job.get("name") or "").lower()
                     and job.get("conclusion") not in {None, "skipped"} for job in jobs)):
            detail += "同年预测也未完成，请一并检查。"
    body = f"{marker}\n@{owner} {detail}\n\n后续失败会更新此处，恢复后自动关闭。"
    if issue:
        if issue["body"] != body:
            api(f"repos/{repo}/issues/{issue['number']}", "PATCH", body=body)
        return "updated"
    created = api(f"repos/{repo}/issues", "POST", title=f"【对个号】{label}异常",
                  body=body, assignees=[owner])
    if owner not in {user["login"] for user in created["assignees"]}:
        raise RuntimeError("GitHub did not assign the alert to the repository owner")
    return "opened"


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    print("Calendar alert:", notify(os.environ["GITHUB_REPOSITORY"], event["workflow_run"]))
