-- AgentScope 内嵌自持的助手会话/状态表（路线 B：AgentState→SQLite，跨请求与重启恢复）。
-- 会话 id 保留 durable:<uuid> 形状：它是 opId 前缀，换形状会让重启后的幂等键漂移、重复扣费。
-- 本文件由 runtime/schema.py 在开库时幂等应用，不占用 local_schema_migrations 版本号（见该文件说明）。

CREATE TABLE IF NOT EXISTS `assistant_sessions` (
  `session_id` text PRIMARY KEY,
  `user_id` text NOT NULL,
  `canvas_id` text,
  `current` numeric NOT NULL DEFAULT 0,
  `title` text,
  `created_at` datetime,
  `updated_at` datetime
);

CREATE INDEX IF NOT EXISTS `idx_assistant_sessions_canvas` ON `assistant_sessions`(`user_id`, `canvas_id`, `updated_at`);

CREATE TABLE IF NOT EXISTS `assistant_agent_states` (
  `session_id` text PRIMARY KEY,
  `user_id` text,
  `state_json` text,
  `reply_id` text,
  `parked_tool_calls_json` text,
  `updated_at` datetime
);

-- 轮次留痕：/assistant/history 的 turns 数据源（Node 路线里由 pi-durable 的会话 sqlite 承担，
-- 路线 B 必须 Python 自持）。payload_json 存 publicDurableTurn 白名单投影，outputs 读时重算。
CREATE TABLE IF NOT EXISTS `assistant_turn_records` (
  `turn_id` text PRIMARY KEY,
  `session_id` text NOT NULL,
  `user_id` text NOT NULL,
  `canvas_id` text NOT NULL,
  `request_id` text,
  `payload_json` text NOT NULL,
  `created_at` datetime,
  `updated_at` datetime
);

CREATE INDEX IF NOT EXISTS `idx_assistant_turn_records_session` ON `assistant_turn_records`(`session_id`, `created_at`);

CREATE TABLE IF NOT EXISTS `assistant_detached_lines` (
  `turn_id` text NOT NULL,
  `seq` integer NOT NULL,
  `line` text NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`turn_id`, `seq`)
);

-- 可配置助手注册表（导演/预设/自定义/团队）。内置助手随 ensure_default_agents 播种，
-- 用户可改名/改人设/换模型，但内置身份、工具边界与启用状态由代码锁定。
CREATE TABLE IF NOT EXISTS `assistant_agents` (
  `user_id` text NOT NULL,
  `agent_id` text NOT NULL,
  `name` text NOT NULL,
  `description` text NOT NULL DEFAULT '',
  `persona` text NOT NULL DEFAULT '',
  `tool_mode` text NOT NULL DEFAULT 'edit'
    CHECK (`tool_mode` IN ('read', 'edit', 'director')),
  `tool_ids_json` text NOT NULL DEFAULT '[]',
  `skill_ids_json` text NOT NULL DEFAULT '[]',
  `model_key` text,
  `member_modes_json` text NOT NULL DEFAULT '{}',
  `member_duties_json` text NOT NULL DEFAULT '{}',
  `team_member_ids_json` text NOT NULL DEFAULT '[]',
  `builtin` integer NOT NULL DEFAULT 0,
  `enabled` integer NOT NULL DEFAULT 1,
  `sort_order` integer NOT NULL DEFAULT 0,
  `created_at` text NOT NULL,
  `updated_at` text NOT NULL,
  PRIMARY KEY (`user_id`, `agent_id`)
);

CREATE UNIQUE INDEX IF NOT EXISTS `idx_assistant_agents_name` ON `assistant_agents`(`user_id`, `name`);

-- 回合身份快照：历史里显示当时的助手名/种类，助手被改名或删除后旧回合不漂移。
CREATE TABLE IF NOT EXISTS `assistant_turn_agents` (
  `turn_id` text PRIMARY KEY,
  `session_id` text NOT NULL,
  `user_id` text NOT NULL,
  `agent_id` text NOT NULL,
  `agent_snapshot_json` text NOT NULL,
  `created_at` text NOT NULL
);

CREATE INDEX IF NOT EXISTS `idx_assistant_turn_agents_session`
  ON `assistant_turn_agents`(`session_id`, `created_at`);

-- 自定义助手/团队的会话上下文。导演继续沿用 assistant_agent_states（ACL 兼容旧历史），
-- 其余助手按 (session_id, agent_id) 分区，避免同一对话里切换助手时上下文互相串线。
CREATE TABLE IF NOT EXISTS `assistant_agent_contexts` (
  `session_id` text NOT NULL,
  `agent_id` text NOT NULL,
  `user_id` text NOT NULL,
  `state_json` text NOT NULL,
  `reply_id` text,
  `parked_tool_calls_json` text NOT NULL DEFAULT '[]',
  `updated_at` text NOT NULL,
  PRIMARY KEY (`session_id`, `agent_id`)
);

-- 设计模板本身随应用分发。覆盖按修订追加，恢复默认也保留历史。
CREATE TABLE IF NOT EXISTS assistant_profile_overrides (
    user_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    base_version INTEGER NOT NULL,
    changes_json TEXT NOT NULL,
    PRIMARY KEY (user_id, profile_id, revision)
);

CREATE TABLE IF NOT EXISTS assistant_design_runs (
    user_id TEXT NOT NULL, canvas_id TEXT NOT NULL, session_id TEXT NOT NULL,
    team_id TEXT NOT NULL, run_id TEXT NOT NULL, revision INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    PRIMARY KEY (user_id, canvas_id, session_id, team_id, run_id)
);

CREATE TABLE IF NOT EXISTS assistant_design_artifacts (
    user_id TEXT NOT NULL, canvas_id TEXT NOT NULL, session_id TEXT NOT NULL,
    team_id TEXT NOT NULL, run_id TEXT NOT NULL, stage_id TEXT NOT NULL,
    version INTEGER NOT NULL, owner_id TEXT NOT NULL, inputs_json TEXT NOT NULL,
    content TEXT NOT NULL,
    PRIMARY KEY (user_id, canvas_id, session_id, team_id, run_id, stage_id, version)
);

-- 同一用户在一个会话内对同一份草稿重试，保留原批次及内容摘要。
CREATE TABLE IF NOT EXISTS assistant_design_batches (
    user_id TEXT NOT NULL, canvas_id TEXT NOT NULL, session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL, batch_key TEXT NOT NULL, draft_hash TEXT NOT NULL,
    PRIMARY KEY (user_id, canvas_id, session_id, agent_id, batch_key)
);

-- 私有副本在创建时冻结来源配置，后续编辑沿用覆盖表。
CREATE TABLE IF NOT EXISTS assistant_design_profiles (
    user_id TEXT NOT NULL, profile_id TEXT NOT NULL, profile_json TEXT NOT NULL,
    PRIMARY KEY (user_id, profile_id)
);

-- 仅存用户主动确认的方向文本和出处，不保存模型思考内容。
CREATE TABLE IF NOT EXISTS assistant_design_rules (
    user_id TEXT NOT NULL, project_key TEXT NOT NULL, revision INTEGER NOT NULL,
    source_canvas TEXT NOT NULL, run_id TEXT NOT NULL, direction_version INTEGER NOT NULL,
    choice TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, project_key, revision)
);
