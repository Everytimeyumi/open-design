"""版本化设计模板与私有覆盖。旧助手注册表不参与写入。"""
import json
import os
import secrets
import sqlite3
from pathlib import Path


def entry_enabled(team=False):
    """停入口不改存量模板、回合或运行，旧身份继续走旧协议。"""
    return (os.getenv("OPENDESIGN_DESIGN_PROFILES", "1") == "1"
            and (not team or os.getenv("OPENDESIGN_DESIGN_TEAMS", "1") == "1"))


def validate(cards):
    """校验内置身份及席位引用，含负责人在内不超过九人。"""
    for key, card in cards.items():
        if key != card["id"] or not key.startswith("od_") or card["version"] != 1:
            raise ValueError("invalid template")
        if not card["prompt"].strip() or not 0 < len(card["name"].strip()) <= 40:
            raise ValueError("invalid identity")
        if card["kind"] == "agent":
            if card["mode"] not in ("read", "edit"):
                raise ValueError("invalid mode")
            continue
        if card["kind"] != "team" or not 2 <= len(card["slots"]) <= 9:
            raise ValueError("invalid team")
        ids = [slot["id"] for slot in card["slots"]]
        if len(set(ids)) != len(ids) or ids[0] != card["lead"]:
            raise ValueError("invalid lead or duplicate slot")
        for slot in card["slots"]:
            role = cards.get(slot["id"])
            if not role or role["kind"] != "agent":
                raise ValueError("invalid member")
            if not set(slot["skills"]) <= set(role["skills"] + role["optional"]):
                raise ValueError(f"invalid skill scope: {key}/{slot['id']}")


# 阶段成果经负责人交付。文字岗位只读画布与方法，视觉与评审岗位还可读取授权素材。
STAGE_ACCESS = {"brief": (), "canvas": ("canvas.get",), "reference": ("canvas.get", "skill.get"),
                "read": ("canvas.get", "asset.get", "skill.get")}


def catalog():
    """每次给调用方独立的模板副本，重名不改变 ID。"""
    path = Path(__file__).parents[1] / "assets/design_profiles.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    cards = {row["id"]: row for row in rows}
    if len(cards) != len(rows):
        raise ValueError("duplicate id")
    validate(cards)
    for card in cards.values():
        if card["kind"] == "team":
            card["memberAccess"] = {
                slot["id"]: "reference" if slot["id"] in ("od_copy", "od_strategy") else "read"
                for slot in card["slots"][1:]}
    return cards


def bases(conn, user_id):
    """从内置定义与当前用户私有快照构造干净基线，恢复时不读取当前覆盖。"""
    cards = catalog()
    for key, raw in conn.execute("SELECT profile_id, profile_json FROM assistant_design_profiles "
                                 "WHERE user_id=? ORDER BY rowid", (user_id,)):
        cards[key] = json.loads(raw)
    validate(cards)
    return cards


def _roster(cards, lead, members, *, require_enabled):
    ids = [lead, *members] if isinstance(members, list) else []
    if (not 2 <= len(ids) <= 9 or not all(isinstance(key, str) for key in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("请选择一位负责人和一至八位不同成员")
    if "od_review" in members and members[-1] != "od_review":
        raise ValueError("设计评审师应排在创作成员之后")
    if "od_brand" in members and "od_visual" in members and members.index("od_brand") > members.index("od_visual"):
        raise ValueError("品牌规范必须先于视觉应用")
    slots = []
    for key in ids:
        role = cards.get(key)
        if not role or role["kind"] != "agent" or (require_enabled and role.get("unavailable")):
            raise ValueError("团队只能引用可用的独立设计助手")
        slots.append({"id": key, "skills": list(role["skills"]), "output": role["deliverables"],
                      "boundary": role["boundary"]})
    return slots


def create(conn, user_id, payload):
    """复制个人或团队，或按用户明确选择的角色创建新团队。只存可信候选配置。"""
    cards = resolve(conn, user_id)
    name = _checked({"name": payload.get("name")})["name"]
    if set(payload) == {"name", "copyFrom", "revision"}:
        origin = payload["copyFrom"]
        source = cards.get(origin) if isinstance(origin, str) else None
        if not source or source["unavailable"]:
            raise ValueError("来源不可用")
        if type(payload["revision"]) is not int or source["revision"] != payload["revision"]:
            raise ValueError("revision conflict")
        card = {k: v for k, v in source.items() if k not in {
            "changes", "conflict", "revision", "unavailable", "memberOrder", "members"}}
        if source["kind"] == "team":
            card["workflowSource"] = source.get("workflowSource", origin)
        card.update(origin=origin, originRevision=source["revision"], originVersion=source["version"])
    elif set(payload) == {"name", "lead", "members"}:
        lead = payload["lead"]
        slots = _roster(cards, lead, payload["members"], require_enabled=True)
        card = {"kind": "team", "version": 1, "lead": lead, "slots": slots, "enabled": True,
                "tools": cards[lead]["tools"], "origin": "user", "inputs": "目标、受众、交付形式与硬约束",
                "prompt": "按用户简报和确认范围分派只读成员。区分未决问题、草稿与已验证结果。",
                "workflow": ["核对简报与设计方向", "按席位交接草稿", "评审并汇总交付"],
                "example": "需求清单、成员交付、问题及后续操作"}
    else:
        raise ValueError("模板创建参数无效")
    if not entry_enabled(card["kind"] == "team"):
        raise ValueError("设计入口已关闭")
    prefix = "od_team_custom_" if card["kind"] == "team" else "od_custom_"
    key = prefix + secrets.token_hex(10)
    card.update(id=key, name=name, private=True)
    validate({**cards, key: card})
    conn.execute("INSERT INTO assistant_design_profiles VALUES (?,?,?)",
                 (user_id, key, json.dumps(card, ensure_ascii=False)))
    return key


def resolve(conn, user_id):
    """返回用户最新覆盖；模板版本冲突时暂停使用并保留旧差异。"""
    if not user_id:
        raise ValueError("missing user")
    cards = bases(conn, user_id)
    for key, card in cards.items():
        row = conn.execute(
            "SELECT revision, base_version, changes_json FROM assistant_profile_overrides "
            "WHERE user_id=? AND profile_id=? ORDER BY revision DESC LIMIT 1",
            (user_id, key),
        ).fetchone()
        card["revision"] = row[0] if row else 0
        card["changes"] = json.loads(row[2]) if row else {}
        card["conflict"] = bool(row and row[1] != card["version"])
        if not card["conflict"]:
            card.update(_checked(card["changes"]))
            if "members" in card:
                old_ids = {s["id"] for s in card["slots"]}
                new_ids = {card["lead"], *card["members"]}
                if old_ids != new_ids or card["slots"][0]["id"] != card["lead"]:
                    card["workflowSource"] = "user"
                    card["workflow"] = ["核对简报与方向", "逐席位交接", "评审并汇总交付"]
                    card["slots"] = _roster(cards, card["lead"], card["members"], require_enabled=False)
                else:
                    slots = {s["id"]: s for s in card["slots"]}
                    card["slots"] = [slots[k] for k in [card["lead"], *card["members"]]]
            if "memberOrder" in card:
                slots = {slot["id"]: slot for slot in card["slots"]}
                card["slots"] = [slots[key] for key in [card["lead"], *card["memberOrder"]]]
        card["unavailable"] = [key] if card["conflict"] or not card["enabled"] else []
    for card in cards.values():
        for slot in card.get("slots", []):
            if cards[slot["id"]]["unavailable"]:
                card["unavailable"].append(slot["id"])
    return cards


def _checked(fields):
    if not isinstance(fields, dict):
        raise ValueError("invalid changes")
    limits = {"lead": 64, "modelKey": 200, "name": 40, "description": 200, "persona": 2000}
    result = {}
    for key, value in fields.items():
        if key == "memberAccess" and isinstance(value, dict):
            if not all(isinstance(k, str) and isinstance(v, str) and v in STAGE_ACCESS for k, v in value.items()):
                raise ValueError("invalid member access")
            result[key] = value
        elif key == "leadAccess" and value in ("read", "edit", "generate"):
            result[key] = value
        elif key == "memberDuties" and isinstance(value, dict):
            if not all(isinstance(k, str) and isinstance(v, str) and len(v) <= 1000 for k, v in value.items()):
                raise ValueError("invalid member duties")
            result[key] = {k: v.strip() for k, v in value.items() if v.strip()}
        elif key == "stageEdits" and isinstance(value, dict):
            for stage, edit in value.items():
                if not isinstance(edit, dict) or set(edit) - {"check", "after"}:
                    raise ValueError("invalid stage")
                after, check = edit.get("after", []), edit.get("check", "")
                if (not isinstance(check, str) or len(check) > 500 or not isinstance(after, list)
                        or not all(isinstance(k, str) for k in after) or len(after) != len(set(after))):
                    raise ValueError("invalid stage edit")
            result[key] = value
        elif key == "limits" and isinstance(value, list):
            if len(value) != 2 or not all(type(n) is int and n > 0 for n in value):
                raise ValueError("invalid limits")
            result[key] = value
        elif key in ("allowedOps", "memberOrder", "members", "allowedSkills") and isinstance(value, list):
            if not all(isinstance(x, str) for x in value) or len(set(value)) != len(value):
                raise ValueError("invalid list")
            result[key] = value
        elif key in ("enabled", "useProjectMemory") and isinstance(value, bool):
            result[key] = value
        elif key in limits and isinstance(value, str) and len(value) <= limits[key]:
            if key == "name" and not value.strip():
                raise ValueError("empty name")
            result[key] = value.strip()
        else:
            raise ValueError("invalid field")
    return result


def saved_revision(conn, user_id, profile_id, revision):
    """只读个人覆盖字段，不回放旧版权限或将其套到当前模板上。"""
    if type(revision) is not int or not 1 <= revision <= 2**63 - 1:
        return None
    card = bases(conn, user_id).get(profile_id)
    if not card or not entry_enabled(card["kind"] == "team"):
        return None
    row = conn.execute(
        "SELECT base_version, changes_json FROM assistant_profile_overrides "
        "WHERE user_id=? AND profile_id=? AND revision=?", (user_id, profile_id, revision)
    ).fetchone()
    if not row:
        return None
    return {"revision": revision, "baseVersion": row[0], "changes": _checked(json.loads(row[1]))}


def save_override(conn, user_id, profile_id, expected, fields, *, reset=False):
    """追加差异并返回新修订。事务由调用方管理，并发写入冲突不得覆盖。"""
    cards = resolve(conn, user_id)
    card = cards.get(profile_id)
    if not card or type(expected) is not int or card["revision"] != expected:
        raise ValueError("revision conflict")
    if card["conflict"] and not reset:
        raise ValueError("template version conflict")
    changes = {} if reset else {**card["changes"], **_checked(fields)}
    if "allowedSkills" in changes:
        if card["kind"] != "agent" or not set(changes["allowedSkills"]) <= set(card["skills"] + card["optional"]):
            raise ValueError("invalid skills")
    if "limits" in changes:
        maximum = (32, 40) if card["kind"] == "team" else (12, 20)
        if any(n > m for n, m in zip(changes["limits"], maximum)):
            raise ValueError("invalid limits")
    if "lead" in changes or "members" in changes:
        if card["kind"] != "team" or not card.get("private"):
            raise ValueError("请先复制内置团队再替换成员")
        lead = changes.get("lead", card["lead"])
        members = changes.get("members", [s["id"] for s in card["slots"][1:]])
        _roster(cards, lead, members, require_enabled=True)
        if "memberOrder" in fields:
            if set(fields["memberOrder"]) != set(members):
                raise ValueError("invalid slots")
            members = fields["memberOrder"]
            _roster(cards, lead, members, require_enabled=True)
        if ("members" in fields or "lead" in fields) and "stageEdits" not in fields:
            changes["stageEdits"] = {}
        changes.update(lead=lead, members=members)
        changes.pop("memberOrder", None)
    if not reset and ({"memberAccess", "memberDuties", "leadAccess", "members"} & changes.keys()):
        if card["kind"] != "team":
            raise ValueError("only teams have seats")
        ids = set(changes.get("members", [s["id"] for s in card["slots"][1:]]))
        lead = changes.get("lead", card["lead"])
        for field, allowed in (("memberAccess", ids), ("memberDuties", ids | {lead})):
            if set(fields.get(field, {})) - allowed:
                raise ValueError("unknown member")
            values = card.get(field, {})
            if field == "memberAccess":
                values = {**values, **fields.get(field, {})}
            else:
                values = fields.get(field, values)
            if values or field in changes:
                changes[field] = {k: v for k, v in values.items() if k in allowed}
    if "allowedOps" in changes:
        from .design_scope import SUPPORTED
        ceiling = capabilities(bases(conn, user_id), profile_id, "canvas") & SUPPORTED
        if not set(changes["allowedOps"]) <= ceiling:
            raise ValueError("invalid tools")
    if "memberOrder" in changes:
        order = changes["memberOrder"]
        expected_ids = {s["id"] for s in card.get("slots", [])[1:]}
        if not order or set(order) != expected_ids or ("od_review" in order and order[-1] != "od_review"):
            raise ValueError("invalid slots")
        if "od_brand" in order and "od_visual" in order and order.index("od_brand") > order.index("od_visual"):
            raise ValueError("invalid dependencies")
    if "stageEdits" in changes:
        from .design_runs import _graph
        if card["kind"] != "team":
            raise ValueError("only teams have stages")
        candidate = {**card, **changes}
        if ("members" in fields or "lead" in fields) and changes["stageEdits"]:
            raise ValueError("请先保存席位变更再编辑阶段")
        _graph(candidate)
    try:
        conn.execute(
            "INSERT INTO assistant_profile_overrides "
            "(user_id, profile_id, revision, base_version, changes_json) VALUES (?,?,?,?,?)",
            (user_id, profile_id, expected + 1, card["version"], json.dumps(changes)),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("revision conflict") from exc
    return expected + 1


_PACKS = {
    "R": {"canvas.get", "asset.get", "skill.get"},
    "Q": {"builtin:AskUser"},
    "M": {"model.catalog", "task.get"},
    "N": {"canvas.nodes.create", "canvas.edge.create"},
    "E": {"canvas.node.update", "canvas.node.move", "canvas.node.bind_asset"},
    "G": {"canvas.node.configure", "canvas.generation.propose"},
    "F": {"canvas.script.prepare", "canvas.script.rows.append", "canvas.script.row.update"},
}


def capabilities(cards, key, mode, *, plan=False, member=False, policy="inherit", allowed=(), role_limited=False):
    """解析候选工具上限。视觉输入独立授权，实际执行还须校验注册表、目标和字段。"""
    card = cards[key]
    role = cards[card.get("lead", key)]
    if card.get("unavailable") or policy == "none" or mode not in ("read-only", "canvas", "full-access"):
        return set()
    # 单独使用的预置角色共用画布能力，团队使用原始岗位上限。
    solo = card["kind"] == "agent" and not (card.get("private") or member or role_limited)
    packs = set(_PACKS) if solo else set(card["tools"]).intersection(role["tools"])
    if member:
        packs &= {"R"}
    if plan or mode == "read-only" or (not solo and role["mode"] == "read"):
        packs &= {"R", "Q", "M"}
    ops = set().union(*(_PACKS[p] for p in packs if p in _PACKS))
    if not solo and "G" not in role["tools"]:
        ops -= {"canvas.node.move", "canvas.node.bind_asset"}
    if policy == "allowlist":
        return ops.intersection(allowed)
    return ops if policy == "inherit" else set()


def role_boundary(card, *, as_member=False):
    """团队沿用岗位说明，单人使用保留专业要求并移除旧画布限制。"""
    if as_member or card.get("private"):
        return card.get("boundary", "")
    return card.get("soloBoundary", card.get("boundary", ""))


def runtime_agent(cards, key, *, as_member=False):
    """只投放已有服务端调用约束的个人能力。团队需通过阶段执行器。"""
    from .agent_registry import Agent
    from .design_scope import SUPPORTED

    card = cards.get(key)
    if not card:
        return None
    tools = capabilities(cards, key, "canvas", role_limited=as_member) & SUPPORTED
    if card["kind"] == "team" and "allowedOps" in cards[card["lead"]]:
        tools &= set(cards[card["lead"]]["allowedOps"])
    # 预置单人固定拥有画布工具。旧白名单仍约束团队席位及私人副本。
    if "allowedOps" in card and (as_member or card.get("private") or card["kind"] == "team"):
        tools &= set(card["allowedOps"])
    if card["kind"] == "team":
        lead = cards[card["lead"]]
        delivery = card.get("leadAccess", "generate")
        if delivery == "read":
            tools &= _PACKS["R"] | _PACKS["Q"] | _PACKS["M"]
        elif delivery == "edit":
            tools.discard("canvas.generation.propose")

        def scoped(slot):
            if "skill.get" not in STAGE_ACCESS[card.get("memberAccess", {}).get(slot["id"], "read")]:
                return ()
            role = cards[slot["id"]]
            return tuple(k for k in slot["skills"] if k in role.get("allowedSkills", slot["skills"])
                         and "skill.get" in role.get("allowedOps", ["skill.get"]) and "skill.get" in tools)

        return Agent(agent_id=key, name=card["name"], model_key=card.get("modelKey", ""), builtin=not card.get("private", False), enabled=not card.get("unavailable"),
                     design_vision="V" in card["tools"] and "V" in lead["tools"],
                     description=card["inputs"], persona="\n".join([lead["prompt"], lead["boundary"], card["inputs"], card["prompt"],
                     card["slots"][0]["boundary"], card["slots"][0]["output"],
                     *card["workflow"], card.get("persona", ""), card.get("memberDuties", {}).get(card["lead"], "")]),
                     tool_mode="read" if delivery == "read" else lead["mode"],
                     selectable_skill_ids=tuple(dict.fromkeys(k for slot in card["slots"] for k in scoped(slot))),
                     skill_ids=scoped(card["slots"][0]), use_project_memory=card.get("useProjectMemory", True) and lead.get("useProjectMemory", True), tool_ids=tuple(sorted(tools)),
                     team_member_ids=tuple(s["id"] for s in card["slots"][1:]),
                     design_version=(card["version"], card.get("revision", 0)), design_limits=tuple(card.get("limits", ())))
    solo = not as_member and not card.get("private")
    boundary = role_boundary(card, as_member=as_member)
    return Agent(agent_id=key, name=card["name"], model_key=card.get("modelKey", ""), builtin=not card.get("private", False), enabled=not card.get("unavailable"),
                 persona="\n".join([card["prompt"], card["inputs"], boundary, card.get("soloDeliverables", card["deliverables"]) if solo else card["deliverables"],
                                    "交付检查示例（不是本次用户事实）：" + card["example"],
                                    card.get("persona", "")]),
                 description=card.get("description", card["inputs"]), tool_mode="edit" if solo else card["mode"],
                 design_vision="V" in card["tools"], use_project_memory=card.get("useProjectMemory", True),
                 skill_ids=tuple(card.get("allowedSkills", card["skills"] + card["optional"])) if "skill.get" in tools else (), tool_ids=tuple(sorted(tools)),
                 design_version=(card["version"], card.get("revision", 0)), design_limits=tuple(card.get("limits", ())))
