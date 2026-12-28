"""仅依据本次方向草稿解释用户选择，不从模型文案推断决定或授权。"""


def apply_answers(decision, questions, answers):
    """校验选项标识，保留原始选择和可读说明。调用方在原方向确认事务内保存。"""
    if answers is None:
        answers = {}
    if not isinstance(answers, dict) or not answers.keys() <= {q["id"] for q in questions}:
        raise ValueError("方向问题已变化，请重新选择")
    accepted = {}
    lines = [decision["choice"]]
    for q in questions:
        key = q["id"]
        if key not in answers and not q["required"]:
            continue
        value = answers.get(key)
        options = {o["id"]: o["label"] for o in q["options"]}
        if isinstance(value, str) and q["allowCustom"] and 0 < len(value.strip()) <= 200:
            value = text = value.strip()
        elif (isinstance(value, list) and 0 < len(value) <= len(options)
              and (q["multiple"] or len(value) == 1)
              and all(isinstance(v, str) and v in options for v in value)
              and len(set(value)) == len(value)):
            text = "、".join(options[v] for v in value)
        else:
            raise ValueError("请核对方向选项：" + q["label"])
        accepted[key] = value
        lines.append(q["label"] + "：" + text)
    choice = "\n".join(lines)
    if len(choice) > 1000:
        raise ValueError("方向与选项合计超过 1000 字，请精简")
    decision.update(choice=choice, answers=accepted)


def recommended_draft(key, draft, version):
    """仅消费已验证草稿的推荐顺序。缺少必选推荐或组合过长时保留人工选择，不代签、不写项目记忆。"""
    decision = {"version": version, "automatic": True, "choice": "沿用本次代表页面草稿"}
    if key == "direction":
        first, label = next(iter(draft["directions"].items()))
        decision.update(directionId=first, choice=f"{first} · {label}")
        questions = draft.get("questions", [])
        try:
            apply_answers(decision, questions, {q["id"]: q["recommended"] for q in questions if q["recommended"]})
        except ValueError:
            return None
    return decision
