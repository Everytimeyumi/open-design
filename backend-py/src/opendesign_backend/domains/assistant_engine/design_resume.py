"""设计助手的问询与写入确认共用原回合授权，恢复前不消耗停泊状态。"""
import json

from ..assistant import turns
from . import agent_registry, assistant_agent_state, design_memory, design_runs, turn_budget


class ResumeMismatch(ValueError):
    pass


def resume_context(conn, data_dir, user_id, canvas_id, session_id, turn_id, agent, members, meta, mode):
    previous = meta.get("turnId")
    prior = turns._row(conn, previous)
    bound = assistant_agent_state.load_turn_agent(conn, previous)
    snapshot = agent_registry.turn_snapshot(conn, user_id, agent, members)
    context = design_memory.context_scope(conn, user_id, canvas_id, agent)
    if (not prior or prior["user_id"] != user_id or prior["canvas_id"] != canvas_id
            or prior["durable_session_id"] != session_id or not bound
            or bound["snapshot"].get("snapshotHash") != snapshot["snapshotHash"]
            or bound["snapshot"].get("designContext") != context or prior["permission_mode"] != mode):
        raise ResumeMismatch("原回合配置、项目或权限已变化，请核对后重试")
    snapshot.update(designContext=context, storyboard=bound["snapshot"].get("storyboard") is True,
                    designRunId=bound["snapshot"].get("designRunId", previous))
    delivery = None
    if agent.team_member_ids and not meta.get("planMode"):
        scope = (user_id, canvas_id, session_id, agent.agent_id)
        run = design_runs.latest(conn, scope)
        snapshot["deliveryVersion"] = bound["snapshot"].get("deliveryVersion")
        if (not run or run["id"] != snapshot["designRunId"] or run["state"] != "done"
                or run["current"]["delivery"] != snapshot["deliveryVersion"]):
            raise ResumeMismatch("团队交付已变更，请重新核对")
        design_runs.check(conn, scope, run)
        turn_budget.open_design_budget(data_dir, session_id, run["id"], True).verify_run(run)
        delivery = design_runs.StageTurn(conn, scope, turn_id, None, confirming=True)
    inputs = {"permission_mode": mode, "selected_node_ids": turns._loads_list(prior["selected_node_ids"]),
              "asset_ids": turns._loads_list(prior["referenced_asset_ids"]),
              "skill_pins": turns._loads_list(prior["skill_pins_json"])}
    # 每次确认都会产生新回合。仅从前一已绑定回合的成功回执继承本次创建的节点。
    if not prior["undone"] and not prior["continuation_invalidated"]:
        for row in turns._succeeded_by_turn(conn, user_id, previous):
            if row["op"] == "canvas.nodes.create":
                receipt = json.loads(row["result_json"])
                if receipt.get("canvasId") == canvas_id:
                    inputs["selected_node_ids"].extend(item["id"] for item in receipt["created"])
    return inputs, snapshot, delivery

def parked_meta(conn, user_id, canvas_id, session_id, agent_id, reply_id, *, question):
    """按已保存的回复 ID 定位原记录。会话里可另有不同身份或不同权限的新消息。"""
    if not reply_id:
        return {}
    path = "$.pendingQuestion.requestId" if question else "$.pendingConfirm.replyId"
    row = conn.execute(
        "SELECT payload_json FROM assistant_turn_records WHERE user_id=? AND canvas_id=? AND session_id=? "
        "AND json_extract(payload_json,'$.agentId')=? AND json_extract(payload_json,?)=? ORDER BY rowid DESC LIMIT 1",
        (user_id, canvas_id, session_id, agent_id, path, reply_id)).fetchone()
    return json.loads(row[0]) if row else {}
