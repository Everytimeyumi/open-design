"""校验阶段评审。模型只能引用宿主提供的成果版本，不能赋予审批权限。"""
import json

FIELDS = ("issueId", "artifactId", "location", "requirement", "evidence", "severity", "owner", "fix", "recheck")


def instructions(run):
    index = {k: {"version": v, "owner": run["stages"][k]["owner"]} for k, v in run["current"].items()}
    return ("当前仅做评审，不改写上游交付。逐项核对当前版本的完整字段，以具体字段值为依据。"
            "区分用户要求的概念稿与上架实测。不得将未约定的验收条件作为阻塞问题。"
            "未实测项列入 unverified，不得宣称已实测。简明合并同类问题，保留所有阻塞项。"
            "只输出紧凑 JSON 对象，不附代码围栏。先输出 issues 数组，再写未实测项 unverified 字符串数组和非空 summary（建议 100 字内）。"
            "问题逐项填写 version 整数及以下非空文本字段：" + "、".join(FIELDS)
            + "。severity 只能为 blocker 或 suggestion。artifactId 必须对应索引键，owner 和 version 必须与索引一致。"
            + "无问题时 issues 为 []。成果索引：" + json.dumps(index, ensure_ascii=False))


def check_review(run, text):
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {"error": "评审必须为 JSON 对象"}
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str) or not data["summary"].strip():
        return {"error": "缺少评审结论 summary"}
    unseen = data.get("unverified")
    if not isinstance(unseen, list) or not all(isinstance(v, str) and v.strip() for v in unseen):
        return {"error": "未实测项 unverified 必须是文本列表"}
    issues = data.get("issues")
    if not isinstance(issues, list) or len(issues) > 50:
        return {"error": "issues 必须是最多 50 项的问题列表"}
    seen = set()
    checked = []
    for i, issue in enumerate(issues):
        for field in FIELDS:
            if not isinstance(issue, dict) or not isinstance(issue.get(field), str) or not issue[field].strip():
                return {"error": f"issues[{i}].{field} 缺失"}
        key = issue["artifactId"]
        if issue["issueId"] in seen or issue["severity"] not in ("blocker", "suggestion"):
            return {"error": f"issues[{i}] 编号重复或 severity 无效"}
        seen.add(issue["issueId"])
        if (key not in run["current"] or type(issue.get("version")) is not int
                or issue["version"] != run["current"][key] or issue["owner"] != run["stages"][key]["owner"]):
            return {"error": f"issues[{i}] 成果、版本或作者不匹配"}
        checked.append({k: issue[k] for k in (*FIELDS, "version")})
    return {"summary": data["summary"], "issues": checked, "unverified": unseen}


def preserves_blockers(original, candidate):
    """格式修复不得删除或降级原评审中已有的阻塞项。"""
    try:
        previous = json.loads(original)
        current = json.loads(candidate)
    except (ValueError, RecursionError):
        # 截断的原文只允许拼接，不用全新结论替换无法解析的评审。
        return candidate.startswith(original)
    issues = previous.get("issues") if isinstance(previous, dict) else None
    if not isinstance(issues, list):
        return False
    blockers = [i for i in issues if isinstance(i, dict) and i.get("severity") == "blocker"]
    return all(any(new["severity"] == "blocker" and all(new[k] == old.get(k)
                   for k in ("issueId", "artifactId", "evidence")) for new in current["issues"])
               for old in blockers)
