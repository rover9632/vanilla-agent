-- 0001_init —— 运行时事实的 14 张表（docs/plan.md §6，ADR-015）。
--
-- "agent 能做什么"在 config/ 文件里，这里只有"agent 做了什么"。
-- 刻意不存在：任何配置/registry 表（permission_rule/skill/subagent_def/
-- mcp_server/mcp_tool/plugin/plugin_resource/hook/secret/settings/
-- sandbox_release）。schema_version 由 app/db/migrate.py 自己建，不在本文件。
--
-- 约定（写死在这里，后续迁移跟随）：
-- * id 类型：应用生成身份、需要跨重启/跨 API 引用的行用 TEXT（UUIDv7，
--   T0.3）：users/sessions/workspace/thread/message/run/artifact/interrupt；
--   纯 append-only 内部行用 INTEGER AUTOINCREMENT：message_part/tool_call/
--   event_log/usage/compaction/audit_log（event_log.id 兼任全局游标）。
-- * 时间一律 TEXT ISO-8601（UTC，应用层经 app.core.clock 写入 ⇒ 时间源
--   可注入、可冻结测试）。**不用 DEFAULT CURRENT_TIMESTAMP**：那会绕过
--   clock，测试就无法控制时间了。
-- * 金额 REAL（cost_usd）仅作展示与聚合；§8.10 的预算闸门计数用 token 整数。
-- * JSON 列 *_json：TEXT + json_valid CHECK（JSON1，ADR-003 的版本下限
--   保证可用）。
-- * 级联图以"抹除用户 = 抹除其全部运行时数据"为轴：users 删除级联
--   sessions/workspace/thread→message→message_part、run→event_log/
--   tool_call/interrupt、usage；唯独 audit_log SET NULL —— 审计是安全
--   证据，不随账号消失。
-- * thread.model / permission_mode、run.status 等"必须 ∈ snapshot 允许
--   集"的值（§6 注）在**应用层写前校验**，不靠 CHECK：能力集是部署的
--   配置文件，DB 不该知道它。
-- * CHECK 枚举集合取自 plan §4/§6 的字面值。已复核：run.status（T4.4，删
--   cancelling）、tool_call.status（T6.2，加 cancelled）；仍待复核：
--   workspace.container_state（TODO(T6.4)）。复核后由 test_db_migrate 的结构
--   守卫把两侧集合钉成相等，DDL 与 repo 谁都不能单方面漂移。

-- 迁移内部不使用事务控制语句（app/db/migrate.py 逐文件包事务）。

-- === 用户与认证（ADR-004：无 role 列）====================================

CREATE TABLE users (
    id                  TEXT PRIMARY KEY,
    email               TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pw_hash             TEXT NOT NULL,      -- hex(hashlib.scrypt(...))，§8.1
    pw_alg              TEXT NOT NULL,      -- 参数编进串（如 scrypt-r16-p1-n...），升级用
    status              TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active','disabled')),  -- 仅运维 CLI 改
    max_concurrent_runs INTEGER NOT NULL CHECK (max_concurrent_runs >= 1),
    daily_token_budget  INTEGER NOT NULL CHECK (daily_token_budget >= 0),
    created_at          TEXT NOT NULL,
    last_login_at       TEXT,
    register_ip         TEXT                -- §8.11 注册限速/滥用排查
) STRICT;

CREATE TABLE sessions (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,       -- sha256(原始 cookie token)，§8.1
    expires_at  TEXT NOT NULL,              -- 滑动过期（T3.2 触碰续期）
    last_seen_at TEXT NOT NULL,
    user_agent  TEXT,
    ip          TEXT
) STRICT;

-- 沙箱运行态（限额/网络模式来自 settings.yaml，不入库，ADR-015）
CREATE TABLE workspace (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    root_path       TEXT NOT NULL,          -- host 侧 bind mount 源
    container_ref   TEXT,                   -- 容器 id/label，重启对账用（ADR-005）
    container_state TEXT NOT NULL DEFAULT 'absent'
                    CHECK (container_state IN ('absent','running','stopped')),  -- TODO(T6.4) 复核
    idle_deadline   TEXT,
    created_at      TEXT NOT NULL
) STRICT;

-- === 对话与运行 ============================================================

CREATE TABLE thread (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id    TEXT REFERENCES workspace(id) ON DELETE SET NULL,
    title           TEXT,
    model           TEXT NOT NULL,          -- 写前校验 ∈ snapshot.allowed_models（§6）
    temperature     REAL CHECK (temperature IS NULL OR temperature BETWEEN 0.0 AND 2.0),
    permission_mode TEXT NOT NULL,          -- 写前校验 ∈ snapshot.allowed_modes
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','archived')),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    archived_at     TEXT,
    -- 正向引用：CREATE 时 run 还不存在，SQLite 在 DML 时才解析父表；
    -- 同一迁移里两表都会建成，安全。
    last_run_id     TEXT REFERENCES run(id) ON DELETE SET NULL
) STRICT;

CREATE TABLE run (
    id               TEXT PRIMARY KEY,
    thread_id        TEXT NOT NULL REFERENCES thread(id) ON DELETE CASCADE,
    user_id          TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    parent_run_id    TEXT REFERENCES run(id) ON DELETE SET NULL,  -- subagent（T10）
    agent_name       TEXT,                  -- NULL = 主 agent
    status           TEXT NOT NULL
                     CHECK (status IN ('pending','running','awaiting_input',
                                       'completed','failed','cancelled')),
                     -- 状态机定稿（T4.4）：**没有 `cancelling` 状态**。取消是一个请求位
                     -- （cancel_requested）而不是一个状态：`status='running' AND
                     -- cancel_requested=1` 表达的正是"已请求取消、正在收尾"，且比合并成
                     -- 单一状态多保留了"从哪个状态进入收尾"这一事实；而崩溃后卡在
                     -- cancelling 的 run 与卡在 running 的 run 需要同一种对账（T4.5），
                     -- 所以多一个状态换不到任何新信息，只多一种悬挂形态。
                     -- 可写集合的权威是 app/db/runs.py 的 RUN_ACTIVE|RUN_TERMINAL（create/
                     -- set_status 对集合外的值抛 ValueError）；两者相等由
                     -- tests/unit/test_db_migrate.py 的 CHECK 解析守卫钉住 —— 这条守卫是
                     -- "就地收紧 0001" 之所以安全的原因：任何一侧漂移都会在这里红，而不是
                     -- 等到某个 run 卡在没人认识的状态上。
    model            TEXT NOT NULL,
    turn_count       INTEGER NOT NULL DEFAULT 0 CHECK (turn_count >= 0),
    max_turns        INTEGER NOT NULL CHECK (max_turns >= 1),
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    error_code       TEXT,                  -- run 失败码（T13.5 完成登记表）
    in_tok           INTEGER NOT NULL DEFAULT 0 CHECK (in_tok >= 0),
    out_tok          INTEGER NOT NULL DEFAULT 0 CHECK (out_tok >= 0),
    cache_read_tok   INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tok >= 0),
    cost_usd         REAL NOT NULL DEFAULT 0.0 CHECK (cost_usd >= 0.0),
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0,1)),  -- /cancel 幂等位
    config_version   INTEGER NOT NULL,      -- ADR-015：这轮用的哪套能力
    params_json      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(params_json))
) STRICT;

CREATE TABLE message (
    id          TEXT PRIMARY KEY,
    thread_id   TEXT NOT NULL REFERENCES thread(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL CHECK (seq >= 1),   -- thread 内顺序（不变量#2 的 message 侧）
    role        TEXT NOT NULL CHECK (role IN ('system','user','assistant','tool')),
    run_id      TEXT REFERENCES run(id) ON DELETE SET NULL,
    -- §7 幂等：重复提交返回同一 run_id。NULL = 非客户端提交（assistant/tool/系统行）。
    client_msg_id TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE (thread_id, seq)
) STRICT;

-- §7 幂等：同一 thread 内 client_msg_id 唯一（NULL = 服务端生成行，不参与去重）。
CREATE UNIQUE INDEX idx_message_client_msg ON message(thread_id, client_msg_id)
    WHERE client_msg_id IS NOT NULL;

-- 消息按 part 存储便于回放渲染（§6）；顺序 ORDER BY id（append-only）。
CREATE TABLE message_part (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
    type        TEXT NOT NULL CHECK (type IN ('text','tool_call','tool_result',
                                              'thinking','image','file')),
    body_json   TEXT NOT NULL CHECK (json_valid(body_json)),
    artifact_id TEXT REFERENCES artifact(id) ON DELETE SET NULL
) STRICT;

-- === 真相流与工具（ADR-002）================================================

-- event_log：唯一真相流；id = 全局游标（SSE Last-Event-ID，§7），
-- (run_id, seq) = run 内重放序（不变量#2）。retention 裁剪在 T13.5。
CREATE TABLE event_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    thread_id    TEXT NOT NULL REFERENCES thread(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL CHECK (seq >= 1),
    ts           TEXT NOT NULL,
    type         TEXT NOT NULL,             -- EventType 点分值（§6.2）；发布后不改名
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),  -- 已过 redactor（§8.6）
    source_run_id TEXT REFERENCES run(id) ON DELETE SET NULL,     -- subagent 汇入（不变量#1）
    visibility   TEXT NOT NULL DEFAULT 'ui'
                 CHECK (visibility IN ('ui','internal')),
    UNIQUE (run_id, seq)
) STRICT;

CREATE INDEX idx_event_log_thread_cursor ON event_log(thread_id, id);

CREATE TABLE artifact (
    id                TEXT PRIMARY KEY,
    sha256            TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64),  -- 去重键（T2.5）
    kind              TEXT NOT NULL CHECK (kind IN ('tool_output','file','compact_summary')),
    media_type        TEXT NOT NULL,
    size              INTEGER NOT NULL CHECK (size >= 0),
    storage           TEXT NOT NULL CHECK (storage IN ('path','blob')),
    path              TEXT,                -- 相对 DATA_DIR：artifacts/<sha[0:2]>/<sha>（§11）
    blob              BLOB,                -- v1 全走 path；blob 支路留给小对象
    created_by_run_id TEXT REFERENCES run(id) ON DELETE SET NULL,
    created_at        TEXT NOT NULL,
    CHECK ((storage = 'path'  AND path IS NOT NULL AND blob IS NULL)
        OR (storage = 'blob' AND blob IS NOT NULL AND path IS NULL))
) STRICT;

CREATE TABLE tool_call (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           TEXT NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    call_id          TEXT NOT NULL,        -- 模型侧 tool call id
    tool_name        TEXT NOT NULL,        -- mcp/plugin 带命名空间前缀（§4）
    namespace        TEXT NOT NULL CHECK (namespace IN ('builtin','mcp','plugin')),
    kind             TEXT CHECK (kind IS NULL OR kind IN ('read','write','exec',
                                         'network','interactive','agent','meta')),  -- ToolSpec.kind（§4）
    args_json        TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(args_json)),
    status           TEXT NOT NULL CHECK (status IN ('pending','running','completed',
                                   'failed','denied','cancelled')),  -- T6.2 定稿；与
                                   -- app/db/tool_calls.py 的 TOOL_CALL_* 集合相等（守卫用例）
    started_at       TEXT,
    finished_at      TEXT,
    duration_ms      INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    exit_code        INTEGER,              -- bash/exec 类；NULL=不适用
    artifact_id      TEXT REFERENCES artifact(id) ON DELETE SET NULL,  -- 大输出落盘
    permission_effect TEXT CHECK (permission_effect IS NULL OR
                                  permission_effect IN ('allow','ask','deny')),
    rule_source      TEXT,                 -- "file:line"，只作审计证据（ADR-015），非 FK
    grant_scope      TEXT CHECK (grant_scope IS NULL OR
                                 grant_scope IN ('once','session','none')),  -- 效果不入库（§6）
    error_message    TEXT,
    UNIQUE (run_id, call_id)
) STRICT;

-- 所有 HITL 统一（ADR-012）；事实入库、效果不入库。
CREATE TABLE interrupt (
    id              TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    tool_call_id    INTEGER REFERENCES tool_call(id) ON DELETE SET NULL,
    type            TEXT NOT NULL CHECK (type IN ('permission','question',
                                  'plan_approval','elicitation')),   -- §4
    prompt_json     TEXT NOT NULL CHECK (json_valid(prompt_json)),
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','resolved','expired','cancelled')),  -- §4
    response_json   TEXT CHECK (response_json IS NULL OR json_valid(response_json)),
    created_at      TEXT NOT NULL,
    timeout_at      TEXT NOT NULL,
    resolved_at     TEXT,
    resolver_user_id TEXT REFERENCES users(id) ON DELETE SET NULL    -- 审批必须带身份（§8.9）
) STRICT;

CREATE INDEX idx_interrupt_pending ON interrupt(status, created_at);  -- /interrupts?status=pending 角标

-- === 计量与运维 ============================================================

CREATE TABLE usage (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    run_id           TEXT REFERENCES run(id) ON DELETE SET NULL,
    thread_id        TEXT REFERENCES thread(id) ON DELETE SET NULL,
    model            TEXT NOT NULL,
    in_tok           INTEGER NOT NULL DEFAULT 0 CHECK (in_tok >= 0),
    out_tok          INTEGER NOT NULL DEFAULT 0 CHECK (out_tok >= 0),
    cache_read_tok   INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tok >= 0),
    cache_write_tok  INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tok >= 0),
    cost_usd         REAL NOT NULL DEFAULT 0.0 CHECK (cost_usd >= 0.0),
    tool_calls       INTEGER NOT NULL DEFAULT 0 CHECK (tool_calls >= 0),
    created_at       TEXT NOT NULL
) STRICT;

CREATE INDEX idx_usage_user_time ON usage(user_id, created_at);      -- daily_token_budget（§8.10）

CREATE TABLE compaction (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id           TEXT NOT NULL REFERENCES thread(id) ON DELETE CASCADE,
    run_id              TEXT REFERENCES run(id) ON DELETE SET NULL,
    from_seq            INTEGER NOT NULL CHECK (from_seq >= 1),
    to_seq              INTEGER NOT NULL CHECK (to_seq >= from_seq),  -- 压缩覆盖的 seq 区间
    summary_artifact_id TEXT REFERENCES artifact(id) ON DELETE SET NULL,
    tokens_before       INTEGER NOT NULL CHECK (tokens_before >= 0),
    tokens_after        INTEGER NOT NULL CHECK (tokens_after >= 0)
) STRICT;

-- 登录/登出、session grant、审批决定、reload、config-check 失败（§7/§8）。
-- user_id ON DELETE SET NULL：审计证据不随账号抹除（与业务表相反，故意的）。
-- action 枚举与写入 API（无 HTTP 写入路径）由 T2.6 定。
CREATE TABLE audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT REFERENCES users(id) ON DELETE SET NULL,
    ts          TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT,
    detail_json TEXT CHECK (detail_json IS NULL OR json_valid(detail_json)),
    ip          TEXT
) STRICT;

CREATE INDEX idx_audit_user_time ON audit_log(user_id, ts);
CREATE INDEX idx_run_thread ON run(thread_id, started_at);
CREATE INDEX idx_thread_user_updated ON thread(user_id, updated_at);
