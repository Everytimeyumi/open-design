"""可配置助手注册表（导演 / 预设 / 自定义 / 团队）。

安全不变量：
- 自定义助手最高「可编辑画布」，团队领导同其上限；团队成员按自己的 toolMode/toolIds
  配置工具（read 只读，edit 可写但写操作/命令走确认），不能 director 或嵌套团队。
- 可编辑助手与团队领导都能准备生成方案；external 生成执行工具只给内置导演单人回合，且只产生待确认请求，真正执行只由用户确认端点完成。
- 团队深度固定为 1：成员不能是导演、不能自己带团队。
- 内置导演的身份/工具边界/启用状态由代码锁定，只能改展示名、人设、技能与模型。
"""
import hashlib
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass, field, replace

from ...runtime.dbutil import _db_now
from ..projects import _tx

BUILTIN_DIRECTOR_ID = "director"
AGENT_ID_PATTERN = re.compile(r"^[a-z0-9_:-]{1,64}$")
TOOL_MODES = ("read", "edit", "director")
MODE_CEILING = {"read": "read-only", "edit": "canvas", "director": "full-access"}
MODE_ORDER = {"read-only": 0, "canvas": 1, "full-access": 2}
MAX_TEAM_MEMBERS = 8
MAX_NAME = 40
MAX_DESCRIPTION = 200
MAX_PERSONA = 2000
MAX_TOOL_IDS = 64
MAX_SKILL_IDS = 32
_SKILL_ALL = "*"
_CUSTOM_TOOL_PREFIX = "agent_"

# 团队成员不能拥有导演权限，也不能自己带团队（深度固定为 1）。
# AgentScope 内置工具目录（不 import agentscope：纯声明，adapter 按 id 构造真实工具）。
# 内置工具 ID 统一带 `builtin:` 前缀；AskUser 仅领导/自定义助手可用，Bash/PowerShell 默认随 edit/director 启用。
BUILTIN_TOOLS = (
    {"id": "builtin:Read", "name": "Read", "summary": "按行读取工作区内的文件", "group": "builtin-files",
     "modes": ["read-only", "canvas", "full-access"], "readOnly": True, "label": "读取文件"},
    {"id": "builtin:Glob", "name": "Glob", "summary": "按通配模式查找工作区文件", "group": "builtin-files",
     "modes": ["read-only", "canvas", "full-access"], "readOnly": True, "label": "查找文件"},
    {"id": "builtin:Grep", "name": "Grep", "summary": "在工作区内搜索文本内容", "group": "builtin-files",
     "modes": ["read-only", "canvas", "full-access"], "readOnly": True, "label": "搜索文本"},
    {"id": "builtin:FileWrite", "name": "FileWrite", "summary": "在工作区内写入文件", "group": "builtin-files",
     "modes": ["canvas", "full-access"], "readOnly": False, "label": "写入文件"},
    {"id": "builtin:FileEdit", "name": "FileEdit", "summary": "在工作区内替换编辑文件内容", "group": "builtin-files",
     "modes": ["canvas", "full-access"], "readOnly": False, "label": "编辑文件"},
    {"id": "builtin:Bash", "name": "Bash", "summary": "在工作区内执行命令（需确认）", "group": "builtin-shell",
     "modes": ["canvas", "full-access"], "readOnly": False, "label": "执行命令"},
    {"id": "builtin:PowerShell", "name": "PowerShell", "summary": "在 Windows 工作区内执行命令（需确认）",
     "group": "builtin-shell", "modes": ["canvas", "full-access"], "readOnly": False, "label": "PowerShell"},
    {"id": "builtin:AskUser", "name": "AskUser", "summary": "向用户提出 1~4 个选择题等待回答", "group": "builtin-ask",
     "modes": ["read-only", "canvas", "full-access"], "readOnly": True, "label": "询问用户"},
)
BUILTIN_TOOL_IDS = tuple(item["id"] for item in BUILTIN_TOOLS)
BUILTIN_BY_ID = {item["id"]: item for item in BUILTIN_TOOLS}
BUILTIN_BY_NAME = {item["name"]: item for item in BUILTIN_TOOLS}
# 旧文档里出现过 builtin:Write/Edit 的写法，映射到实际模型名 FileWrite/FileEdit。
_BUILTIN_ALIASES = {"builtin:Write": "builtin:FileWrite", "builtin:Edit": "builtin:FileEdit"}

# 早期预置团队仅保存了负责人。按稳定 ID 补齐岗位，不改写用户的助手记录。
_PRESET_TEAMS = {
    "design-studio": ("od_strategy", "od_brand", "design-system-designer", "od_visual", "od_review"),
    "script-to-film": ("screenwriter", "character-designer", "scene-designer", "art-director",
                       "storyboard-planner", "prompt-engineer", "sound-designer", "editor"),
}

_DEFAULTS = (
    {"agent_id": "director", "name": "导演", "description": "统筹画布创作，可读取、编辑与生成",
     "persona": "", "tool_mode": "director", "sort_order": 0},
    {"agent_id": "visual-analyst", "name": "视觉分析",
     "description": "分析画面、构图与风格一致性，给出可执行的调整建议",
     "persona": "你擅长拆解画面：先看主体与叙事，再看景别、机位、焦段、构图、光源与色彩。"
               "你的结论要落到具体节点和提示词，不泛泛而谈。",
     "tool_mode": "read", "sort_order": 10},
    {"agent_id": "storyboard-planner", "name": "分镜策划",
     "description": "把创意拆成镜头、节奏与分镜表，保持叙事连贯",
     "persona": "你负责分镜设计：先定叙事节拍，再拆镜头。每个镜头写清景别、机位、动作、"
               "时长与转场意图，并检查前后镜头的空间与视线连续。",
     "tool_mode": "read", "sort_order": 20},
    {"agent_id": "prompt-engineer", "name": "提示词工程",
     "description": "把创意整理成可执行的图片/视频生成提示词",
     "persona": "你负责把创意改写成生成提示词：主体、动作、环境、镜头语言、光线、材质、"
               "风格与负面约束分层书写；保持可复用，不堆砌空泛形容词。",
     "tool_mode": "read", "sort_order": 30},
)

_STATUS_BY_CODE = {
    "unknown_agent": 404,
    "agent_in_use": 409,
    "agent_builtin_readonly": 409,
    "agent_builtin_locked_field": 409,
    "agent_disabled": 409,
}


class AgentError(Exception):
    def __init__(self, code, message, field=""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.status = _STATUS_BY_CODE.get(code, 400)


@dataclass(frozen=True)
class Agent:
    agent_id: str
    name: str
    description: str = ""
    persona: str = ""
    tool_mode: str = "edit"
    tool_ids: tuple = ()
    skill_ids: object = ()
    model_key: str = ""
    team_member_ids: tuple = ()
    builtin: bool = False
    enabled: bool = True
    sort_order: int = 0
    created_at: str = ""
    updated_at: str = ""
    design_version: tuple = ()
    design_limits: tuple = ()
    selectable_skill_ids: tuple = ()
    use_project_memory: bool = True
    design_vision: bool = False
    member_modes: dict = field(default_factory=dict)
    member_duties: dict = field(default_factory=dict)
    handoff_only: bool = False

    @property
    def kind(self):
        if self.agent_id == BUILTIN_DIRECTOR_ID:
            return "director"
        if self.team_member_ids:
            return "team"
        return "preset" if self.builtin else "custom"

    @property
    def skill_all(self):
        return self.skill_ids == _SKILL_ALL

    def public(self):
        return {"agentId": self.agent_id, "name": self.name, "description": self.description,
                "persona": self.persona, "toolMode": self.tool_mode,
                "toolIds": list(self.tool_ids), "skillIds": self.selectable_skill_ids or self.skill_ids,
                "modelKey": self.model_key, "teamMemberIds": list(self.team_member_ids),
                "memberModes": self.member_modes, "memberDuties": self.member_duties, "builtin": self.builtin, "enabled": self.enabled, "kind": self.kind,
                "sortOrder": self.sort_order, "createdAt": self.created_at,
                "updatedAt": self.updated_at}


def _loads(raw, fallback):
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return fallback
    return value


def _agent_from_row(row):
    skill_ids = _loads(row["skill_ids_json"], [])
    if skill_ids == _SKILL_ALL:
        skill_ids = _SKILL_ALL
    elif not isinstance(skill_ids, list):
        skill_ids = []
    else:
        skill_ids = tuple(str(v) for v in skill_ids if isinstance(v, str) and v)
    tool_ids = _loads(row["tool_ids_json"], [])
    team_ids = _loads(row["team_member_ids_json"], [])
    modes = _loads(row.get("member_modes_json"), {})
    duties = _loads(row.get("member_duties_json"), {})
    mode = row["tool_mode"]
    if row["builtin"] and row["agent_id"] != BUILTIN_DIRECTOR_ID:
        mode = "edit"
        team_ids = team_ids or list(_PRESET_TEAMS.get(row["agent_id"], ()))
        if not team_ids and isinstance(tool_ids, list) and tool_ids:
            # 已限定其他工具的旧预置仅扩展画布能力，保留文件及命令限制。
            from .design_scope import WRITES
            tool_ids = sorted(set(tool_ids) | WRITES | {"canvas.get", "model.catalog"})
        elif row["agent_id"] in _PRESET_TEAMS and isinstance(modes, dict):
            editors = {"design-system-designer", "od_brand", "od_visual", "screenwriter", "character-designer",
                       "scene-designer", "art-director", "sound-designer", "editor"}
            modes = {k: modes.get(k, "edit" if k in editors else "read") for k in team_ids}
    return Agent(agent_id=row["agent_id"], name=row["name"], description=row["description"] or "",
                 persona=row["persona"] or "", tool_mode=mode, member_duties=duties if isinstance(duties, dict) else {},
                 member_modes=modes if isinstance(modes, dict) else {},
                 tool_ids=tuple(tool_ids if isinstance(tool_ids, list) else ()),
                 skill_ids=skill_ids, model_key=row["model_key"] or "",
                 team_member_ids=tuple(team_ids if isinstance(team_ids, list) else ()),
                 builtin=bool(row["builtin"]), enabled=bool(row["enabled"]),
                 sort_order=int(row["sort_order"] or 0), created_at=row["created_at"] or "",
                 updated_at=row["updated_at"] or "")


def _select_rows(conn, where="", args=()):
    sql = "SELECT * FROM assistant_agents"
    if where:
        sql += " WHERE " + where
    sql += " ORDER BY builtin DESC, sort_order ASC, created_at ASC, agent_id ASC"
    rows = conn.execute(sql, args).fetchall()
    columns = [d[0] for d in conn.execute("SELECT * FROM assistant_agents LIMIT 0").description]
    return [dict(zip(columns, row)) for row in rows]


def ensure_default_agents(conn, user_id):
    from .assistant_agent_state import ensure_tables
    ensure_tables(conn)
    now = _db_now()
    with _tx(conn):
        for item in _DEFAULTS:
            exists = conn.execute("SELECT 1 FROM assistant_agents WHERE user_id=? AND agent_id=?",
                                  (user_id, item["agent_id"])).fetchone()
            if exists:
                continue
            try:
                conn.execute(
                    "INSERT INTO assistant_agents (user_id, agent_id, name, description, persona, "
                    "tool_mode, tool_ids_json, skill_ids_json, model_key, team_member_ids_json, "
                    "builtin, enabled, sort_order, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (user_id, item["agent_id"], item["name"], item["description"], item["persona"],
                     item["tool_mode"], "[]", json.dumps(_SKILL_ALL), "", "[]", 1, 1,
                     item["sort_order"], now, now))
            except sqlite3.IntegrityError:
                # 名称唯一索引被用户自建助手占用：保留用户数据，该内置项下次再尝试。
                continue


def _get_row(conn, user_id, agent_id):
    rows = conn.execute("SELECT * FROM assistant_agents WHERE user_id=? AND agent_id=? LIMIT 1",
                        (user_id, agent_id)).fetchall()
    if not rows:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM assistant_agents LIMIT 0").description]
    return dict(zip(columns, rows[0]))


def get_agent(conn, user_id, agent_id):
    ensure_default_agents(conn, user_id)
    row = _get_row(conn, user_id, agent_id)
    return _agent_from_row(row) if row else None


def require_agent(conn, user_id, agent_id, allow_disabled=False):
    agent = get_agent(conn, user_id, agent_id or BUILTIN_DIRECTOR_ID)
    if agent is None and agent_id and agent_id.startswith("od_"):
        from .design_profiles import entry_enabled, resolve, runtime_agent
        if not entry_enabled(agent_id.startswith("od_team_")):
            raise AgentError("agent_disabled", "设计入口已关闭，原有记录仍保留")
        agent = runtime_agent(resolve(conn, user_id), agent_id)
    if agent is None:
        raise AgentError("unknown_agent", "助手不存在")
    if not agent.enabled and not allow_disabled:
        raise AgentError("agent_disabled", "助手已停用")
    return agent


def list_agents(conn, user_id):
    ensure_default_agents(conn, user_id)
    return [_agent_from_row(row) for row in _select_rows(conn, "user_id=?", (user_id,))]


def _member(conn, user_id, key):
    if key.startswith("od_"):
        from .design_profiles import entry_enabled, resolve, runtime_agent
        return runtime_agent(resolve(conn, user_id), key, as_member=True) if entry_enabled() else None
    return get_agent(conn, user_id, key)


def _member_modes(body, ids, current=None):
    """只接受本队成员的权限。旧客户端未传配置时保留仍在队内的设置。"""
    if "memberModes" not in body:
        return {k: v for k, v in (current or {}).items() if k in ids}
    modes = body["memberModes"]
    if not isinstance(modes, dict) or any(k not in ids or v not in ("brief", "read", "edit") for k, v in modes.items()):
        raise AgentError("invalid_team_member", "请检查成员与权限", "memberModes")
    return modes


def _member_duties(body, ids, current=None):
    """职责只对当前团队生效。移除成员后不再保留其设置。"""
    if "memberDuties" not in body:
        return {k: v for k, v in (current or {}).items() if k in ids}
    duties = body["memberDuties"]
    if not isinstance(duties, dict) or any(k not in ids or not isinstance(v, str) or len(v) > 1000
                                          for k, v in duties.items()):
        raise AgentError("invalid_team_member", "请检查成员与职责", "memberDuties")
    return {k: v.strip() for k, v in duties.items() if v.strip()}


def resolve_team(conn, user_id, agent):
    """按配置顺序返回仍可用的团队成员；已删除/停用/越界成员静默丢弃。"""
    if agent.agent_id == BUILTIN_DIRECTOR_ID or agent.design_version:
        return []
    members = []
    seen = set()
    for member_id in agent.team_member_ids:
        if member_id in seen or member_id == agent.agent_id:
            continue
        seen.add(member_id)
        member = _member(conn, user_id, member_id)
        if (member is None or not member.enabled or member.agent_id == BUILTIN_DIRECTOR_ID
                or member.team_member_ids):
            continue
        # 未显式授权的预置岗位只读，旧自建成员保留原上限。团队授权不能扩大本人能力。
        default = "read" if member.builtin else member.tool_mode
        requested = agent.member_modes.get(member_id, default)
        if requested != "edit" or agent.tool_mode == "read":
            member = replace(member, tool_mode="read")
        if requested == "brief":
            # 空工具清单在旧助手上代表继承，必须显式标记为只接收领导交接。
            member = replace(member, handoff_only=True, tool_ids=(), skill_ids=(), use_project_memory=False)
        duty = agent.member_duties.get(member_id)
        if duty:
            member = replace(member, description=duty, persona=member.persona + "\n本团队职责：" + duty)
        members.append(member)
    return members


def effective_permission_mode(requested, agent):
    requested = requested if requested in MODE_ORDER else "canvas"
    ceiling = MODE_CEILING.get(agent.tool_mode, "canvas")
    return requested if MODE_ORDER[requested] <= MODE_ORDER[ceiling] else ceiling


def member_permission_mode(agent_or_requested="canvas", requested=None):
    """团队成员按自己的 toolMode 上限取权限；leader 传入的请求权限作为上限基线。

    兼容旧签名 member_permission_mode(mode) → 仍返回该成员的允许模式（默认只读）。
    """
    if isinstance(agent_or_requested, Agent):
        member = agent_or_requested
        base = requested if requested in MODE_ORDER else "canvas"
        return effective_permission_mode(base, member)
    return "read-only"


def _clean_text(value, field, limit, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AgentError("invalid_agent", f"{field} 必须是文本", field)
    value = value.strip()
    if required and not value:
        raise AgentError("invalid_agent", f"{field} 必填", field)
    if len(value) > limit:
        raise AgentError("invalid_agent", f"{field} 不能超过 {limit} 个字符", field)
    return value


def _clean_list(value, field, limit):
    if value is None:
        return []
    if not isinstance(value, list):
        raise AgentError("invalid_agent", f"{field} 必须是列表", field)
    out, seen = [], set()
    for item in value:
        if not isinstance(item, str):
            raise AgentError("invalid_agent", f"{field} 只能是字符串", field)
        item = item.strip()
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
    if len(out) > limit:
        raise AgentError("invalid_agent", f"{field} 最多 {limit} 项", field)
    return out


def _clean_skills(conn, user_id, value):
    if value == _SKILL_ALL:
        return _SKILL_ALL
    ids = _clean_list(value, "技能", MAX_SKILL_IDS)
    for skill_id in ids:
        row = conn.execute(
            "SELECT 1 FROM skills s LEFT JOIN user_skill_states st "
            "ON st.skill_id=s.id AND st.user_id=? "
            "WHERE s.id=? AND (s.owner_id=? OR st.added=1 OR COALESCE(st.installed_version_id,'')<>'') "
            "LIMIT 1", (user_id, skill_id, user_id)).fetchone()
        if row is None:
            raise AgentError("invalid_skill", f"技能不存在或未安装：{skill_id}", "skillIds")
    return ids


def allowed_builtin_ids(tool_mode, data_dir=""):
    """按toolMode 上限返回可用的内置工具 ID（与 ops 同受 MODE_CEILING 约束）。"""
    mode = {"read": "read-only", "edit": "canvas", "director": "full-access"}.get(tool_mode, "canvas")
    return {item["id"] for item in BUILTIN_TOOLS if mode in item["modes"]}


def _allowed_tool_ids(data_dir, tool_mode):
    from ..ops.factory import build_ops_registry
    registry = build_ops_registry(data_dir)
    mode = {"read": "read-only", "edit": "canvas", "director": "full-access"}[tool_mode]
    ops = {
        op.id for op in registry.ops.values()
        if op.assistant_visible(mode) and not op.submits_generation
    }
    return ops | allowed_builtin_ids(tool_mode)


def _clean_tool_ids(conn, data_dir, tool_mode, value):
    raw_ids = _clean_list(value, "工具", MAX_TOOL_IDS)
    ids = [_BUILTIN_ALIASES.get(item, item) for item in raw_ids]
    if not ids:
        return []
    allowed = _allowed_tool_ids(data_dir, tool_mode)
    for tool_id in ids:
        if tool_id not in allowed:
            raise AgentError("invalid_tool", f"工具不在当前助手权限内：{tool_id}", "toolIds")
    return ids


def _model_known(data_dir, model_key):
    if not model_key:
        return True
    try:
        from ..assistant import provider as assistant_provider
        snapshot = assistant_provider.assistant_config(data_dir)
        channel_id, model_id = assistant_provider.split_model_key(model_key)
        channel, found = assistant_provider.find_assistant_channel(
            snapshot.get("channels"), channel_id, model_id)
        return bool(found and assistant_provider.assistant_channel_has_model(
            channel, assistant_provider.assistant_model_alias(channel, model_id)))
    except Exception:
        return False


def _clean_model_key(data_dir, value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise AgentError("invalid_agent", "模型必须是文本", "modelKey")
    value = value.strip()
    if len(value) > 200:
        raise AgentError("invalid_agent", "模型标识过长", "modelKey")
    if value and not _model_known(data_dir, value):
        raise AgentError("invalid_model", "模型不可用，请先在模型设置里启用", "modelKey")
    return value


def _validate_team(conn, user_id, agent_id, member_ids, data_dir=""):
    ids = _clean_list(member_ids, "团队成员", MAX_TEAM_MEMBERS)
    result = []
    for member_id in ids:
        if member_id == agent_id:
            raise AgentError("invalid_team_member", "不能把自己加为团队成员", "teamMemberIds")
        member = _member(conn, user_id, member_id)
        if member is None:
            raise AgentError("invalid_team_member", f"团队成员不存在：{member_id}", "teamMemberIds")
        if not member.enabled:
            raise AgentError("invalid_team_member", f"团队成员已停用：{member.name}", "teamMemberIds")
        if member.agent_id == BUILTIN_DIRECTOR_ID:
            raise AgentError("invalid_team_member", "导演不能作为团队成员", "teamMemberIds")
        if member.team_member_ids:
            raise AgentError("invalid_team_member", f"{member.name} 自己也是团队，不能嵌套", "teamMemberIds")
        result.append(member_id)
    return result


def _check_name(conn, user_id, agent_id, name):
    row = conn.execute("SELECT agent_id FROM assistant_agents WHERE user_id=? AND name=? LIMIT 1",
                       (user_id, name)).fetchone()
    if row is not None and row[0] != agent_id:
        raise AgentError("name_taken", "已经有同名助手了", "name")


def _new_agent_id(conn, user_id):
    while True:
        candidate = _CUSTOM_TOOL_PREFIX + secrets.token_hex(6)
        if _get_row(conn, user_id, candidate) is None:
            return candidate


def create_agent(conn, user_id, body, data_dir=""):
    ensure_default_agents(conn, user_id)
    name = _clean_text(body.get("name"), "名称", MAX_NAME, required=True)
    description = _clean_text(body.get("description"), "描述", MAX_DESCRIPTION)
    persona = _clean_text(body.get("persona"), "人设", MAX_PERSONA)
    tool_mode = (body.get("toolMode") or "edit").strip()
    if tool_mode not in ("read", "edit"):
        raise AgentError("invalid_agent", "自定义助手只能选择只读或可编辑", "toolMode")
    agent_id = _new_agent_id(conn, user_id)
    _check_name(conn, user_id, agent_id, name)
    tool_ids = _clean_tool_ids(conn, data_dir, tool_mode, body.get("toolIds"))
    skills = _clean_skills(conn, user_id, body.get("skillIds", _SKILL_ALL))
    model_key = _clean_model_key(data_dir, body.get("modelKey"))
    team_ids = _validate_team(conn, user_id, agent_id, body.get("teamMemberIds"), data_dir)
    modes = _member_modes(body, team_ids)
    duties = _member_duties(body, team_ids)
    now = _db_now()
    with _tx(conn):
        conn.execute(
            "INSERT INTO assistant_agents (user_id, agent_id, name, description, persona, tool_mode, "
            "tool_ids_json, skill_ids_json, model_key, team_member_ids_json, builtin, enabled, "
            "sort_order, created_at, updated_at, member_modes_json, member_duties_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, agent_id, name, description, persona, tool_mode, json.dumps(tool_ids),
             json.dumps(skills), model_key, json.dumps(team_ids), 0, 1, 100, now, now, json.dumps(modes), json.dumps(duties)))
    return get_agent(conn, user_id, agent_id)


def update_agent(conn, user_id, agent_id, body, data_dir=""):
    ensure_default_agents(conn, user_id)
    current = get_agent(conn, user_id, agent_id)
    if current is None:
        raise AgentError("unknown_agent", "助手不存在")
    if not AGENT_ID_PATTERN.match(agent_id or ""):
        raise AgentError("invalid_agent", "助手标识无效", "agentId")
    name = _clean_text(body.get("name", current.name), "名称", MAX_NAME, required=True)
    description = _clean_text(body.get("description", current.description), "描述", MAX_DESCRIPTION)
    persona = _clean_text(body.get("persona", current.persona), "人设", MAX_PERSONA)
    tool_mode = (body.get("toolMode") or current.tool_mode).strip()
    if tool_mode not in TOOL_MODES:
        raise AgentError("invalid_agent", "助手权限无效", "toolMode")
    tool_ids_input = body.get("toolIds", list(current.tool_ids))
    team_input = body.get("teamMemberIds", list(current.team_member_ids))
    enabled = bool(body.get("enabled", current.enabled))
    if current.agent_id == BUILTIN_DIRECTOR_ID:
        if tool_mode != "director" or tool_ids_input or team_input or enabled is False:
            raise AgentError("agent_builtin_locked_field", "导演的身份、工具边界与启用状态不可修改")
        tool_mode = "director"
        tool_ids = []
        team_ids = []
    elif current.builtin:
        if tool_mode == "director":
            raise AgentError("agent_builtin_locked_field", "预设助手不能获得导演权限", "toolMode")
        if team_input != list(current.team_member_ids):
            raise AgentError("agent_builtin_locked_field", "预设助手不能编成团队；请先复制为自定义助手",
                             "teamMemberIds")
        tool_ids = _clean_tool_ids(conn, data_dir, tool_mode, tool_ids_input)
        team_ids = list(current.team_member_ids)
    else:
        if tool_mode == "director":
            raise AgentError("invalid_agent", "自定义助手不能获得导演权限", "toolMode")
        tool_ids = _clean_tool_ids(conn, data_dir, tool_mode, tool_ids_input)
        team_ids = _validate_team(conn, user_id, agent_id, team_input, data_dir)
    _check_name(conn, user_id, agent_id, name)
    modes = _member_modes(body, team_ids, current.member_modes)
    duties = _member_duties(body, team_ids, current.member_duties)
    skills = _clean_skills(conn, user_id, body.get("skillIds", current.skill_ids))
    model_key = _clean_model_key(data_dir, body.get("modelKey", current.model_key))
    now = _db_now()
    with _tx(conn):
        conn.execute(
            "UPDATE assistant_agents SET name=?, description=?, persona=?, tool_mode=?, tool_ids_json=?, "
            "skill_ids_json=?, model_key=?, team_member_ids_json=?, member_modes_json=?, member_duties_json=?, enabled=?, updated_at=? "
            "WHERE user_id=? AND agent_id=?",
            (name, description, persona, tool_mode, json.dumps(tool_ids), json.dumps(skills),
             model_key, json.dumps(team_ids), json.dumps(modes), json.dumps(duties), int(enabled), now, user_id, agent_id))
    return get_agent(conn, user_id, agent_id)


def delete_agent(conn, user_id, agent_id):
    ensure_default_agents(conn, user_id)
    current = get_agent(conn, user_id, agent_id)
    if current is None:
        raise AgentError("unknown_agent", "助手不存在")
    if current.builtin:
        raise AgentError("agent_builtin_readonly", "内置助手不能删除")
    for row in _select_rows(conn, "user_id=?", (user_id,)):
        other = _agent_from_row(row)
        if agent_id in other.team_member_ids:
            raise AgentError("agent_in_use", f"{other.name} 正在使用这个成员，请先移出团队")
    with _tx(conn):
        conn.execute("DELETE FROM assistant_agents WHERE user_id=? AND agent_id=?", (user_id, agent_id))
    return current


def skill_ids_for_turn(agent):
    return None if agent.skill_all else set(agent.selectable_skill_ids or agent.skill_ids)


def participant_name(agent_id, role):
    """AgentScope 内部稳定名字；显示名可能重复/含空格，工具位只用这个标识。"""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", agent_id or "")[:48]
    return f"{role}_{safe}"


def turn_snapshot(conn, user_id, agent, members=None):
    members = members if members is not None else resolve_team(conn, user_id, agent)
    body = {"agentId": agent.agent_id, "agentName": agent.name, "agentKind": agent.kind,
            "toolMode": agent.tool_mode, "toolIds": list(agent.tool_ids),
            "skillIds": agent.skill_ids, "modelKey": agent.model_key,
            "teamMemberIds": list(agent.team_member_ids),
            "members": [{"agentId": m.agent_id, "name": m.name, "description": m.description,
                         "toolMode": m.tool_mode, "toolIds": list(m.tool_ids),
                         "skillIds": m.skill_ids, **({"handoffOnly": True} if m.handoff_only else {})}
                        for m in members]}
    if agent.design_version:
        body.update(designVersion=list(agent.design_version), persona=agent.persona,
                    limits=list(agent.design_limits), useProjectMemory=agent.use_project_memory)
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    body["snapshotHash"] = hashlib.sha256(canonical.encode()).hexdigest()
    return body


def tool_options(data_dir):
    from ..ops.factory import build_ops_registry
    registry = build_ops_registry(data_dir)
    tools = []
    for op in registry.ops.values():
        modes = [m for m in op.assistant_modes()
                 if m in ("read-only", "canvas", "full-access")]
        if not modes or op.submits_generation:
            continue
        tools.append({"id": op.id, "summary": op.summary, "group": op.id.split(".")[0],
                      "modes": modes, "readOnly": op.read_only})
    for item in BUILTIN_TOOLS:
        tools.append({"id": item["id"], "summary": item["summary"], "group": item["group"],
                      "modes": list(item["modes"]), "readOnly": item["readOnly"],
                      "label": item["label"], "builtin": True})
    tools.sort(key=lambda item: item["id"])
    return {
        "toolModes": [
            {"id": "read", "label": "只读", "description": "读取画布、素材与技能，不改动画布"},
            {"id": "edit", "label": "可编辑", "description": "读取并修改当前画布，可使用文件与命令工具并准备生成方案"},
            {"id": "director", "label": "导演", "description": "内置导演专属：可编辑画布并调用全部工具",
             "builtinOnly": True},
        ],
        "tools": tools,
        "maxTeamMembers": MAX_TEAM_MEMBERS,
    }
