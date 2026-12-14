-- 0002_attachments —— M14 的第 15 张表：`attachment`（docs/plan.md §6、ADR-016）。
--
-- 生命周期：staged（已落盘未消费）→ consumed（被某条 message 的 submit 消费）
-- 或 → discarded（TTL 清理，T14.4）。consumed 与 discarded 都是吸收态：
-- repo 侧的全部终态写都是 `status='staged'` 谓词的 CAS（interrupt/tool_call
-- 的先例），"谁先消费"由数据库裁决，不由读到这行的调用方裁决。
--
-- 字节的持有者**不是本表**：附件文件住在用户 workspace（容器 `/work/...`，
-- ADR-006/ADR-016），这里只记"关于那个文件的事实"。刻意不引用 artifact——
-- 那是工具输出的内容寻址 store，`sha256` 全局 UQ 与 per-user 文件所有权相抵；
-- 本表的 sha256 只是上传时刻的审计值，不作去重键（所以没有 UNIQUE 约束）。
--
-- 约定跟随 0001：TEXT 主键 = 应用生成 UUIDv7；时间 = ISO-8601 应用层写；
-- 级联以"抹除用户 = 抹除其数据"为轴。

CREATE TABLE attachment (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    thread_id     TEXT NOT NULL REFERENCES thread(id) ON DELETE CASCADE,
    -- 展示名与消毒后的落盘文件名同源但独立存储：它参与模型可见清单（T14.7），
    -- 不参与寻址；界是行数/响应体的经验值，超限在上传端点就被拒（T14.3）。
    display_name  TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 255),
    media_type    TEXT NOT NULL CHECK (length(media_type) BETWEEN 1 AND 127),
    size          INTEGER NOT NULL CHECK (size >= 0),
    sha256        TEXT NOT NULL CHECK (length(sha256) = 64),
    -- workspace 相对路径，即容器内 /work/ 下那一份（ADR-006）。
    workdir_path  TEXT NOT NULL CHECK (length(workdir_path) BETWEEN 1 AND 512),
    status        TEXT NOT NULL DEFAULT 'staged'
                  CHECK (status IN ('staged','consumed','discarded')),
    created_at    TEXT NOT NULL,
    -- 恰在 consumed 行上非空（interrupt.resolved_at 的配对纪律）：
    -- "最先上传"的读序键是 (created_at, id)，consumed_at 只答"何时被消费"。
    consumed_at   TEXT,
    CHECK ((status = 'consumed') = (consumed_at IS NOT NULL))
) STRICT;

-- thread 内按上传先后的读面（T14.5 校验归属、T14.7 取前 N 张）。
CREATE INDEX idx_attachment_thread_order ON attachment(thread_id, created_at, id);
-- staged 清理扫描（T14.4），idx_interrupt_pending 的同形。
CREATE INDEX idx_attachment_staged ON attachment(status, created_at);
