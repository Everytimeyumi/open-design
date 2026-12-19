"""画布工作流域。

模板 CRUD（不可变 revision 快照 + 素材引用保留）/editor/validate/operations + 运行 start/get/list/retry/select/cancel。
读路径先行：List（created_at DESC）/Get（Template 投影）。
"""
import json

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from ...runtime.dbutil import _db_now, _new_id, _tx
from ..uploads import _normalize_kind

MSG_NOT_FOUND = "工作流或运行记录不存在"


def _rows(conn, sql, params):
    cur = conn.execute(sql, params)
    columns = [d[0] for d in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _normalize_revision(n):
    return 1 if (n or 0) < 1 else n


def _node_view(n):
    out = {"id": n.get("id", ""), "title": n.get("title", ""),
           "mediaType": n.get("mediaType", ""), "role": n.get("role", "")}
    for key in ("resourceId", "text", "sourceTaskId", "operationId", "videoDurationSourceNodeId"):
        if n.get(key):
            out[key] = n[key]
    if n.get("useDefault"):
        out["useDefault"] = True
    if n.get("operationVersion"):
        out["operationVersion"] = n["operationVersion"]
    if n.get("config"):
        out["config"] = n["config"]
    return out


def _edge_view(e):
    out = {"fromNodeId": e.get("fromNodeId", ""), "toNodeId": e.get("toNodeId", "")}
    if e.get("fromPort"):
        out["fromPort"] = e["fromPort"]
    if e.get("toPort"):
        out["toPort"] = e["toPort"]
    if e.get("order"):
        out["order"] = e["order"]
    return out


def _definition_view(d):
    nodes = d.get("nodes")
    edges = d.get("edges")
    outputs = d.get("outputNodeIds")
    out = {"version": d.get("version", 0),
           "nodes": None if nodes is None else [_node_view(n) for n in nodes],
           "edges": None if edges is None else [_edge_view(e) for e in edges],
           "outputNodeIds": None if outputs is None else outputs}
    if d.get("positions"):
        out["positions"] = d["positions"]
    if d.get("editorLayoutVersion"):
        out["editorLayoutVersion"] = d["editorLayoutVersion"]
    if d.get("presentationVersion"):
        out["presentationVersion"] = d["presentationVersion"]
    return out


def _template_view(row):
    definition = json.loads(row["definition_json"]) if row["definition_json"] else {}
    return {"id": row["id"], "revision": _normalize_revision(row["revision"]),
            "name": row["name"] or "", "description": row["description"] or "",
            "definition": _definition_view(definition),
            "createdAt": format_ts(parse_ts(row["created_at"])),
            "updatedAt": format_ts(parse_ts(row["updated_at"]))}


def list_workflows(conn, user_id):
    rows = _rows(conn, "SELECT * FROM canvas_workflows WHERE user_id = ? ORDER BY created_at DESC", (user_id,))
    conn.commit()
    return {"workflows": [_template_view(r) for r in rows]}


def get_workflow(conn, user_id, workflow_id):
    rows = _rows(conn, "SELECT * FROM canvas_workflows WHERE user_id = ? AND id = ? LIMIT 1",
                 (user_id, workflow_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    conn.commit()
    return _template_view(rows[0])

# ---- operations 静态清单 ----

def _port(i, l, m, r=False, mu=False):
    return {"id": i, "label": l, "mediaType": m, "required": r, "multiple": mu}


def _field(k, l, t, **kw):
    f = {"key": k, "label": l, "type": t}
    for key in ("min", "max", "options"):
        if key in kw:
            f[key] = kw[key]
    return f


def _opt(l, v):
    return {"label": l, "value": v}


_GEN_INPUTS = [_port("prompt", "提示词", "text", False, True), _port("referenceImages", "参考图片", "image", False, True),
               _port("referenceVideos", "参考视频", "video", False, True), _port("referenceAudios", "参考音频", "audio", False, True)]


def operations():
    out = []
    names = {"generate.image": "生成图片", "generate.video": "生成视频",
             "generate.audio": "生成音频", "generate.text": "生成文本"}
    for kind in ("image", "video", "audio", "text"):
        fields = [_field("modelOption", "模型", "select"), _field("prompt", "提示词", "textarea"),
                  _field("size", "尺寸", "string"), _field("quality", "质量", "string"),
                  _field("videoSeconds", "时长", "number"), _field("seed", "种子", "number")]
        if kind == "video":
            fields.append(_field("vquality", "清晰度", "select"))
        out.append({"id": "generate." + kind, "version": 1, "name": names["generate." + kind],
                    "outputType": kind, "inputs": [dict(p) for p in _GEN_INPUTS], "fields": fields})
    out.append({"id": "video.depth", "version": 1, "name": "深度动作捕捉", "outputType": "video",
                "inputs": [_port("video", "视频", "video", True, False)], "fields": []})
    out.append({"id": "video.trim", "version": 1, "name": "视频剪辑", "outputType": "video",
                "inputs": [_port("video", "视频", "video", True, False)],
                "fields": [_field("startSeconds", "开始秒数", "number"), _field("endSeconds", "结束秒数", "number")]})
    out.append({"id": "video.merge", "version": 1, "name": "合并选中视频", "outputType": "video",
                "inputs": [_port("videos", "视频片段", "video", True, True)], "fields": []})
    crop = [_field("x", "左侧比例", "number"), _field("y", "顶部比例", "number"),
            _field("width", "宽度比例", "number"), _field("height", "高度比例", "number")]
    out.append({"id": "image.crop", "version": 1, "name": "裁切", "outputType": "image",
                "inputs": [_port("image", "图片", "image", True, False)], "fields": crop})
    out.append({"id": "image.resize", "version": 1, "name": "调整尺寸", "outputType": "image",
                "inputs": [_port("image", "图片", "image", True, False)],
                "fields": [_field("longEdge", "长边像素", "number"),
                           _field("algorithm", "插值算法", "select",
                                  options=[_opt("高质量", "high"), _opt("双线性", "bilinear"), _opt("最近邻", "nearest")])]})
    out.append({"id": "video.crop", "version": 1, "name": "画面裁切", "outputType": "video",
                "inputs": [_port("video", "视频", "video", True, False)], "fields": crop})
    out.append({"id": "video.frame", "version": 1, "name": "关键帧截取", "outputType": "image",
                "inputs": [_port("video", "视频", "video", True, False)], "fields": [_field("seconds", "截帧秒数", "number")]})
    out.append({"id": "video.audio", "version": 1, "name": "音视频分离", "outputType": "audio",
                "inputs": [_port("video", "视频", "video", True, False)], "fields": []})
    out.append({"id": "image.select", "version": 1, "name": "选择图片结果", "outputType": "image",
                "inputs": [_port("images", "候选图片", "image", True, True)], "fields": None})
    out.append({"id": "image.describe", "version": 1, "name": "反推提示词", "outputType": "text",
                "inputs": [_port("image", "参考图片", "image", True, False)],
                "fields": [_field("modelOption", "识图模型", "select"), _field("prompt", "反推要求", "textarea")]})
    for kind in ("image", "video"):
        fmt = "png" if kind == "image" else "mp4"
        formats = [_opt(fmt.upper(), fmt)]
        if kind == "image":
            formats.append(_opt("JPEG", "jpeg"))
        out.append({"id": kind + ".ai-upscale", "version": 1, "name": "AI超分", "outputType": kind,
                    "inputs": [_port(kind, "图片" if kind == "image" else "视频", kind, True, False)],
                    "fields": [_field("modelOption", "超分模型", "select"),
                               _field("scale", "放大倍率", "number", min=1.0, max=4.0),
                               _field("outputFormat", "输出格式", "select", options=formats)]})
    return out

# ---- 运行读路径 ----

def _value_view(v):
    out = {}
    if v.get("resourceId"):
        out["resourceId"] = v["resourceId"]
    if v.get("text"):
        out["text"] = v["text"]
    return out


def _step_view(s):
    out = {"nodeId": s.get("nodeId", ""), "title": s.get("title", ""), "status": s.get("status", "")}
    for key in ("taskId", "error", "resourceId", "text"):
        if s.get(key):
            out[key] = s[key]
    if s.get("candidates"):
        out["candidates"] = [_value_view(v) for v in s["candidates"]]
    return out


def _output_view(o):
    out = {"nodeId": o.get("nodeId", ""), "mediaType": o.get("mediaType", "")}
    if o.get("resourceId"):
        out["resourceId"] = o["resourceId"]
    if o.get("text"):
        out["text"] = o["text"]
    return out


def _run_view(row):
    state = json.loads(row["state_json"]) if row["state_json"] else {}
    out = {"templateRevision": _normalize_revision(row["template_revision"]), "id": row["id"],
           "templateId": row["template_id"], "templateName": row["template_name"] or "",
           "status": row["status"] or ""}
    if state.get("error"):
        out["error"] = state["error"]
    out["steps"] = [_step_view(s) for s in (state.get("steps") or [])]
    out["outputs"] = [_output_view(o) for o in (state.get("outputs") or [])]
    out["createdAt"] = format_ts(parse_ts(row["created_at"]))
    out["updatedAt"] = format_ts(parse_ts(row["updated_at"]))
    return out


def list_runs(conn, user_id, workflow_id):
    get_workflow(conn, user_id, workflow_id)
    rows = _rows(conn, "SELECT * FROM canvas_workflow_runs WHERE user_id = ? AND template_id = ? "
                       "ORDER BY created_at DESC LIMIT 100", (user_id, workflow_id))
    conn.commit()
    return {"runs": [_run_view(r) for r in rows]}


def get_run(conn, user_id, run_id):
    rows = _rows(conn, "SELECT * FROM canvas_workflow_runs WHERE id = ? AND user_id = ? LIMIT 1",
                 (run_id, user_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    conn.commit()
    return _run_view(rows[0])

# ---- 非 compile 写路径：delete / select-image / cancel ----

def delete_workflow(conn, user_id, workflow_id):
    with _tx(conn):
        rows = _rows(conn, "SELECT id FROM canvas_workflows WHERE id = ? AND user_id = ? LIMIT 1",
                     (workflow_id, user_id))
        if not rows:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        conn.execute("DELETE FROM canvas_workflow_resources WHERE owner_id = ? AND user_id = ?",
                     (workflow_id, user_id))
        conn.execute("DELETE FROM canvas_workflow_revisions WHERE template_id = ? AND user_id = ?",
                     (workflow_id, user_id))
        conn.execute("DELETE FROM canvas_workflows WHERE id = ? AND user_id = ?", (workflow_id, user_id))
    return {"id": workflow_id}


def _ready_resource(conn, user_id, resource_id, kind):
    rows = _rows(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                 (resource_id, user_id))
    if not rows or rows[0]["status"] != "ready":
        raise AppError(400, "工作流素材不存在或尚未保存，请先保存素材", reason="invalid_argument")
    if kind and _normalize_kind(rows[0]["kind"], rows[0]["mime_type"]) != kind:
        raise AppError(400, "工作流素材类型与节点不一致", reason="invalid_argument")
    return rows[0]


_MEDIA_OP_IDS = {"image.crop", "image.resize", "video.crop", "video.frame", "video.audio"}


def _step_operation(run_id, node_id):
    import hashlib
    return "canvas-workflow:" + hashlib.sha256((run_id + ":" + node_id).encode("utf-8")).hexdigest()


def _save_run_state(conn, row, state, status):
    payload = {"steps": [_step_view(s) for s in (state.get("steps") or [])],
               "outputs": [_output_view(o) for o in (state.get("outputs") or [])]}
    if state.get("error"):
        payload["error"] = state["error"]
    row["state_json"] = canonical_json(payload)
    row["status"] = status
    row["updated_at"] = _db_now()
    conn.execute("UPDATE canvas_workflow_runs SET state_json = ?, status = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                 (row["state_json"], status, row["updated_at"], row["id"], row["user_id"]))
    return _run_view(row)


def _run_state(row):
    return json.loads(row["state_json"]) if row["state_json"] else {}


def select_image(conn, user_id, run_id, node_id, resource_id):
    rows = _rows(conn, "SELECT * FROM canvas_workflow_runs WHERE id = ? AND user_id = ? LIMIT 1",
                 (run_id, user_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    row = rows[0]
    if row["status"] != "running":
        raise AppError(400, "当前工作流不在等待选择", reason="invalid_argument")
    state = _run_state(row)
    for step in state.get("steps") or []:
        if step.get("nodeId") != node_id:
            continue
        if step.get("status") == "succeeded" and step.get("resourceId") == resource_id:
            conn.commit()
            return _run_view(row)
        if step.get("status") != "waiting_selection":
            raise AppError(400, "此步骤不在等待选图", reason="invalid_argument")
        for cand in step.get("candidates") or []:
            if cand.get("resourceId") != resource_id:
                continue
            _ready_resource(conn, user_id, resource_id, "image")
            step["resourceId"] = resource_id
            step["status"] = "succeeded"
            with _tx(conn):
                view = _save_run_state(conn, row, state, row["status"])
            return view
        raise AppError(400, "请选择本轮生成的候选图片", reason="invalid_argument")
    raise AppError(400, "选择步骤不存在", reason="invalid_argument")


def cancel_run(conn, user_id, run_id):
    from ..task import lifecycle as task_lifecycle
    rows = _rows(conn, "SELECT * FROM canvas_workflow_runs WHERE user_id = ? AND id = ? LIMIT 1",
                 (user_id, run_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    row = rows[0]
    if row["status"] in ("succeeded", "cancelled"):
        conn.commit()
        return _run_view(row)
    state = _run_state(row)
    for step in state.get("steps") or []:
        if step.get("status") in ("pending", "running", "waiting_selection"):
            if not step.get("taskId"):
                task = _rows(conn, "SELECT id FROM tasks WHERE user_id = ? AND client_operation_id = ? LIMIT 1",
                             (user_id, _step_operation(row["id"], step.get("nodeId") or "")))
                if task:
                    step["taskId"] = task[0]["id"]
            if step.get("taskId"):
                try:
                    task_lifecycle.cancel_task(conn, user_id, step["taskId"])
                except Exception:
                    step["error"] = "已停止后续步骤；当前上游任务无法立即取消，请在任务列表查看"
            step["status"] = "cancelled"
    with _tx(conn):
        view = _save_run_state(conn, row, state, "cancelled")
    return view

# ---- compile 依赖写路径：validate / create / update / editor / runs.start ----

def _revision_row(conn, user_id, workflow_id, revision):
    rows = _rows(conn, "SELECT * FROM canvas_workflows WHERE id = ? AND user_id = ? LIMIT 1",
                 (workflow_id, user_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    row = dict(rows[0])
    revision = _normalize_revision(revision)
    if _normalize_revision(row["revision"]) == revision:
        return row
    old = _rows(conn, "SELECT * FROM canvas_workflow_revisions WHERE template_id = ? AND user_id = ? AND revision = ? LIMIT 1",
                (workflow_id, user_id, revision))
    if not old:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    for key in ("revision", "name", "description", "definition_json", "recipe_cipher"):
        row[key] = old[0][key]
    return row


def _persist_references(conn, owner, user_id, refs):
    for rid in sorted(refs):
        cnt = conn.execute("SELECT COUNT(*) FROM resources WHERE id = ? AND user_id = ? AND status = 'ready'",
                           (rid, user_id)).fetchone()[0]
        if cnt != 1:
            raise AppError(400, "工作流素材已被移除，请重新保存素材", reason="invalid_argument")
    for rid in sorted(refs):
        conn.execute("INSERT OR IGNORE INTO canvas_workflow_resources (owner_id,resource_id,user_id) VALUES (?,?,?)",
                     (owner, rid, user_id))


def _compile_presented(conn, data_dir, user_id, definition, existing):
    from .workflow_compile import CompileHost, compile as cw_compile, editor_definition, marshal_recipes
    host = CompileHost(conn, data_dir)
    compiled = cw_compile(host, user_id, definition, existing)
    presented = editor_definition(json.loads(canonical_json(definition)), compiled["Recipes"])
    # 空的 edges 要输出 JSON null，而不是空数组。
    if not presented.get("edges"):
        presented["edges"] = None
    cipher = host.encrypt_setting(marshal_recipes(compiled["Recipes"]))
    return compiled, presented, cipher


def validate_workflow(conn, user_id, cmd, data_dir):
    definition = cmd.get("definition") or {}
    existing = None
    if cmd.get("templateId"):
        revision = cmd.get("templateRevision") or 0
        if revision < 1:
            raise AppError(400, "编辑校验需要有效的模板版本", reason="invalid_argument")
        existing = _revision_row(conn, user_id, cmd["templateId"], revision)
    _compiled, presented, _cipher = _compile_presented(conn, data_dir, user_id, definition, existing)
    return {"valid": True, "definition": _definition_view(presented)}


def create_workflow(conn, user_id, cmd, data_dir):
    name = (cmd.get("name") or "").strip()
    desc = cmd.get("description") or ""
    if not name or len(name) > 100 or len(desc.encode("utf-8")) > 4000:
        raise AppError(400, "请输入 1–100 字的工作流名称，说明不超过 4000 字节", reason="invalid_argument")
    definition = cmd.get("definition") or {}
    compiled, presented, cipher = _compile_presented(conn, data_dir, user_id, definition, None)
    stored = presented if (definition.get("presentationVersion") or 0) > 0 else definition
    definition_json = canonical_json(_definition_view(stored))
    wid, now = _new_id(), _db_now()
    with _tx(conn):
        conn.execute("INSERT INTO canvas_workflows (revision,id,user_id,name,description,definition_json,recipe_cipher,created_at,updated_at) "
                     "VALUES (1,?,?,?,?,?,?,?,?)", (wid, user_id, name, desc, definition_json, cipher, now, now))
        conn.execute("INSERT INTO canvas_workflow_revisions (template_id,revision,user_id,name,description,definition_json,recipe_cipher) "
                     "VALUES (?,1,?,?,?,?,?)", (wid, user_id, name, desc, definition_json, cipher))
        _persist_references(conn, wid, user_id, compiled["References"])
    return get_workflow(conn, user_id, wid)


def update_workflow(conn, user_id, workflow_id, cmd, data_dir):
    name = (cmd.get("name") or "").strip()
    desc = cmd.get("description") or ""
    if not name or len(name) > 100 or len(desc.encode("utf-8")) > 4000:
        raise AppError(400, "工作流名称或说明无效", reason="invalid_argument")
    rows = _rows(conn, "SELECT * FROM canvas_workflows WHERE id = ? AND user_id = ? LIMIT 1", (workflow_id, user_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    row = rows[0]
    expected = cmd.get("expectedRevision") or 0
    if expected != _normalize_revision(row["revision"]):
        raise AppError(409, "工作流已更新，请保留草稿并重新载入比较", reason="conflict")
    definition = cmd.get("definition") or {}
    compiled, presented, cipher = _compile_presented(conn, data_dir, user_id, definition, row)
    stored = presented if (definition.get("presentationVersion") or 0) > 0 else definition
    definition_json = canonical_json(_definition_view(stored))
    new_revision = _normalize_revision(row["revision"]) + 1
    with _tx(conn):
        conn.execute("INSERT OR IGNORE INTO canvas_workflow_revisions (template_id,revision,user_id,name,description,definition_json,recipe_cipher) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (workflow_id, _normalize_revision(row["revision"]), user_id, row["name"], row["description"],
                      row["definition_json"], row["recipe_cipher"]))
        cur = conn.execute("UPDATE canvas_workflows SET revision=?, name=?, description=?, definition_json=?, recipe_cipher=? "
                           "WHERE id=? AND user_id=? AND revision=?",
                           (new_revision, name, desc, definition_json, cipher, workflow_id, user_id, expected))
        if cur.rowcount != 1:
            raise AppError(409, "工作流版本冲突", reason="conflict")
        conn.execute("INSERT INTO canvas_workflow_revisions (template_id,revision,user_id,name,description,definition_json,recipe_cipher) "
                     "VALUES (?,?,?,?,?,?,?)", (workflow_id, new_revision, user_id, name, desc, definition_json, cipher))
        _persist_references(conn, workflow_id, user_id, compiled["References"])
    return get_workflow(conn, user_id, workflow_id)


def editor_workflow(conn, user_id, workflow_id, revision, data_dir):
    from .workflow_compile import CompileHost, editor_definition, present_operations
    if revision == 0:
        revision = get_workflow(conn, user_id, workflow_id)["revision"]
    row = _revision_row(conn, user_id, workflow_id, revision)
    public = _template_view(row)
    host = CompileHost(conn, data_dir)
    recipes = json.loads(host.decrypt_setting(row["recipe_cipher"])) if row["recipe_cipher"] else {}
    public["definition"] = _definition_view(editor_definition(json.loads(row["definition_json"]), recipes))
    return {"workflow": public, "operations": present_operations(host)}


def start_run(conn, user_id, workflow_id, cmd, data_dir):
    import hashlib
    from .workflow_compile import CompileHost, reference_ids, validate
    client_op = (cmd.get("clientOperationId") or "").strip()
    if not client_op or len(client_op) > 128:
        raise AppError(400, "缺少有效的本次运行标识", reason="invalid_argument")
    revision = _normalize_revision(cmd.get("templateRevision") or 0)
    inputs = cmd.get("inputs") or {}
    hash_ = hashlib.sha256(canonical_json({"Template": workflow_id, "Inputs": inputs, "Revision": revision}).encode("utf-8")).hexdigest()
    existing = _rows(conn, "SELECT * FROM canvas_workflow_runs WHERE user_id = ? AND client_operation_id = ? LIMIT 1",
                     (user_id, client_op))
    if existing:
        old = existing[0]
        if old["request_hash"] != hash_:
            legacy = hashlib.sha256(canonical_json({"Template": workflow_id, "Inputs": inputs}).encode("utf-8")).hexdigest()
            if not (_normalize_revision(old["template_revision"]) == 1 and revision == 1 and old["request_hash"] == legacy):
                raise AppError(400, "本次运行标识已用于不同输入，请重新确认运行", reason="invalid_argument")
        conn.commit()
        return _run_view(old)
    row = _revision_row(conn, user_id, workflow_id, revision)
    definition = json.loads(row["definition_json"])
    order, err = validate(definition)
    if err:
        raise err
    host = CompileHost(conn, data_dir)
    recipes = json.loads(host.decrypt_setting(row["recipe_cipher"])) if row["recipe_cipher"] else {}
    nodes = {n["id"]: n for n in order}
    steps, refs = [], set()
    for n in order:
        step = {"nodeId": n["id"], "title": n["title"], "status": "pending"}
        if n["role"] in ("input", "constant"):
            value = {"resourceId": n.get("resourceId") or "", "text": n.get("text") or ""}
            if n["role"] == "input" and n["id"] in inputs:
                ov = inputs[n["id"]] or {}
                value = {"resourceId": ov.get("resourceId") or "", "text": ov.get("text") or ""}
            if n["mediaType"] == "text":
                text = (value["text"] or "").strip()
                if not text or len(text) > 100000:
                    raise AppError(400, "请输入有效文本：" + n["title"], reason="invalid_argument")
                value = {"resourceId": "", "text": text}
            else:
                host.ready_resource(user_id, value["resourceId"], n["mediaType"])
                value = {"resourceId": value["resourceId"], "text": ""}
            step["status"] = "succeeded"
            step["resourceId"] = value["resourceId"]
            step["text"] = value["text"]
        steps.append(step)
    for key in inputs:
        if key not in nodes or nodes[key]["role"] != "input":
            raise AppError(400, "输入不属于此工作流或不允许替换：" + key, reason="invalid_argument")
    for rid in reference_ids(recipes):
        host.ready_resource(user_id, rid, "")
        refs.add(rid)
    for n in order:
        if n.get("resourceId"):
            refs.add(n["resourceId"])
    rid, now = _new_id(), _db_now()
    state = {"steps": steps, "outputs": []}
    with _tx(conn):
        conn.execute("INSERT INTO canvas_workflow_runs (template_revision,id,user_id,client_operation_id,request_hash,template_id,template_name,definition_json,recipe_cipher,state_json,status,created_at,updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (revision, rid, user_id, client_op, hash_, workflow_id, row["name"], row["definition_json"],
                      row["recipe_cipher"], canonical_json(state), "queued", now, now))
        _persist_references(conn, rid, user_id, refs)
    return get_run(conn, user_id, rid)


def _retry_step(host, row, node_id, task, conn, user_id):
    from .workflow_compile import prepare_retry_credentials
    from ..task import lifecycle as task_lifecycle
    if (task.get("operation") or "").startswith("media_upscale") or task.get("type") == "media_upscale":
        # RecoverMediaUpscale 属 P3（超分域）；在此之前超分重试不切流。
        raise AppError(500, "系统处理失败，请稍后重试", reason="internal")
    input_, err = prepare_retry_credentials(host, row, node_id, task)
    if err:
        raise err
    if input_:
        # RetryWithCredentialRefresh 属 P3；凭据刷新重试不切流。
        raise AppError(500, "系统处理失败，请稍后重试", reason="internal")
    return task_lifecycle.retry_task(conn, user_id, task["id"])


def retry_run(conn, user_id, run_id, data_dir):
    from .workflow_compile import CompileHost
    rows = _rows(conn, "SELECT * FROM canvas_workflow_runs WHERE user_id = ? AND id = ? LIMIT 1",
                 (user_id, run_id))
    if not rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    row = rows[0]
    if row["status"] != "failed":
        raise AppError(400, "只有失败的运行可以重试", reason="invalid_argument")
    state = _run_state(row)
    host = CompileHost(conn, data_dir)
    for step in state.get("steps") or []:
        if step.get("status") != "failed":
            continue
        if step.get("taskId"):
            trows = _rows(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                          (step["taskId"], user_id))
            if not trows:
                raise AppError(500, "系统处理失败，请稍后重试", reason="internal")
            task = trows[0]
            if task["status"] not in ("queued", "running"):
                task = _retry_step(host, row, step.get("nodeId") or "", task, conn, user_id)
            step["taskId"] = task["id"]
        step["status"] = "pending"
        step["error"] = ""
    state["error"] = ""
    with _tx(conn):
        view = _save_run_state(conn, row, state, "queued")
    return view