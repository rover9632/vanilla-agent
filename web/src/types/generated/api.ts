// GENERATED FILE — DO NOT EDIT.
// Produced by scripts/gen_typescript.py from the service's pydantic wire models
// (docs/plan.md T5.3, ADR-013). Change the Python models, then run `make gen-ts`
// and commit the result; `make lint` fails if this file no longer matches.
//
// Reading the shapes:
//   * field names are snake_case, exactly as the API sends and accepts them;
//   * every key of a response type is present (a nullable value is `T | null`,
//     never an absent key), so a reducer needs no `undefined` handling;
//   * a request body keeps `?` on fields the server defaults;
//   * `Record<string, unknown>` members (`Event.payload`, `ApiError.details`) are
//     untyped at the producer today — narrow them with a type guard in web/lib,
//     and when the producer gains a model the type here gains it too;
//   * `ApiErrorEnvelope` is the body of every *handled* failure. A 404/405 raised by
//     routing itself (unknown path or method) is Starlette's `{"detail": ...}`.

// json-schema-to-typescript 16.0.0

export interface ActiveRunView {
  id: string;
  status: string;
  started_at: string;
  cancel_requested: boolean;
}

export interface ApiError {
  code: ApiErrorCode;
  message: string;
  request_id: string | null;
  details?: {
    [k: string]: unknown;
  };
}

export type ApiErrorCode =
  | "client_error"
  | "conflict"
  | "internal_error"
  | "invalid_request"
  | "not_found"
  | "payload_too_large"
  | "permission_denied"
  | "provider_error"
  | "rate_limited"
  | "server_error"
  | "unauthenticated"
  | "unsupported_field"
  | "validation_failed";

export interface ApiErrorEnvelope {
  error: ApiError;
}

export interface AttachmentRef {
  attachment_id: string;
}

export interface AttachmentView {
  attachment_id: string;
  thread_id: string;
  display_name: string;
  media_type: string;
  size: number;
  workdir_path: string;
}

export interface AuthUser {
  user_id: string;
  email: string;
  status: "active" | "disabled";
  created_at: string;
  last_login_at: string | null;
  max_concurrent_runs: number;
  daily_token_budget: number;
}

export interface CancelRunResponse {
  run_id: string;
  status: string;
  cancel_requested: boolean;
  requested: boolean;
  interrupted: boolean;
  already_terminal: boolean;
}

export interface CapabilitiesResponse {
  tools: CapabilityTool[];
  skills: CapabilitySkill[];
  agents: CapabilityAgent[];
}

export interface CapabilityAgent {
  slug: string;
  name: string;
  description: string;
}

export interface CapabilitySkill {
  slug: string;
  name: string;
  description: string;
  when_to_use: string | null;
}

export interface CapabilityTool {
  name: string;
  description: string;
  requires_approval: boolean;
}

export interface CreateThreadBody {
  model?: string | null;
  permission_mode?: string | null;
  temperature?: number | null;
  title?: string | null;
}

export interface Event {
  v: 1;
  seq: number;
  cursor: number;
  ts: string;
  thread_id: string;
  run_id: string;
  source_run_id: string | null;
  type: EventType;
  payload: {
    [k: string]: unknown;
  };
}

export type EventType =
  | "run.started"
  | "run.status"
  | "run.finished"
  | "run.failed"
  | "run.cancelled"
  | "message.started"
  | "text.delta"
  | "thinking.delta"
  | "message.completed"
  | "message.steered"
  | "tool_call.started"
  | "tool_call.args_delta"
  | "tool_call.completed"
  | "tool_call.failed"
  | "permission.requested"
  | "permission.resolved"
  | "interrupt.raised"
  | "interrupt.resolved"
  | "hook.started"
  | "hook.finished"
  | "hook.blocked"
  | "subagent.started"
  | "subagent.finished"
  | "context.compacted"
  | "usage"
  | "error"
  | "heartbeat";

export interface Interrupt {
  id: string;
  run_id: string;
  tool_call_id: number | null;
  type: "permission" | "question" | "plan_approval" | "elicitation";
  prompt: {
    [k: string]: unknown;
  };
  status: "pending" | "resolved" | "expired" | "cancelled";
  response: {
    [k: string]: unknown;
  } | null;
  created_at: string;
  timeout_at: string;
  resolved_at: string | null;
  resolver_user_id: string | null;
}

export interface InterruptPage {
  interrupts: Interrupt[];
  truncated: boolean;
}

export interface InterruptRaisedPayload {
  interrupt_id: string;
  type: "permission" | "question" | "plan_approval" | "elicitation";
  prompt: {
    [k: string]: unknown;
  };
}

export interface InterruptResolvedPayload {
  interrupt_id: string;
  status: "resolved" | "expired" | "cancelled";
  response: {
    [k: string]: unknown;
  } | null;
}

export interface LoginBody {
  email: string;
  password: string;
}

export interface LoginResponse {
  user: AuthUser;
  session_expires_at: string;
}

export interface LogoutResponse {
  status: "logged_out";
  was_live: boolean;
}

export interface MCPServerStatus {
  name: string;
  transport: "stdio" | "streamable_http";
  enabled: boolean;
  requires_approval: boolean;
  state: "not_connected" | "connecting" | "connected" | "degraded";
  tool_count: number | null;
  last_error: string | null;
}

export interface MeResponse {
  user: AuthUser;
  session_expires_at: string;
}

export interface MessagePage {
  messages: MessageView[];
  next_after_seq: number | null;
}

export interface MessagePartView {
  type: "text" | "tool_call" | "tool_result" | "thinking" | "image" | "file";
  payload: {
    [k: string]: unknown;
  };
  artifact_id: string | null;
}

export interface MessageSteeredPayload {
  turn: number;
  /**
   * @minItems 1
   */
  message_ids: [string, ...string[]];
  chars: number;
}

export interface MessageView {
  id: string;
  seq: number;
  role: "system" | "user" | "assistant" | "tool";
  run_id: string | null;
  client_msg_id: string | null;
  created_at: string;
  parts: MessagePartView[];
}

export interface PasswordChangeBody {
  current_password: string;
  new_password: string;
}

export interface PasswordChangeResponse {
  sessions_revoked: number;
}

export interface PermissionAnswer {
  decision: "allow" | "deny";
  scope: ("once" | "session") | null;
}

export interface PermissionPrompt {
  tool: string;
  kind: string;
  target: string | null;
  mode: string;
  reason: string;
  grant_pattern: string | null;
  scopes: ("once" | "session")[];
}

export interface PlanAnswer {
  decision: "allow" | "deny";
  mode?: string | null;
}

export interface PlanPrompt {
  tool: string;
  from_mode: string;
  /**
   * @minItems 1
   * @maxItems 4
   */
  modes:
    | [string]
    | [string, string]
    | [string, string, string]
    | [string, string, string, string];
  plan: string;
  reason: string;
}

export interface PostMessageBody {
  content: string;
  attachments?: AttachmentRef[];
  client_msg_id?: string | null;
}

export interface QuestionAnswer {
  /**
   * @minItems 1
   * @maxItems 4
   */
  answers:
    | [QuestionAnswerItem]
    | [QuestionAnswerItem, QuestionAnswerItem]
    | [QuestionAnswerItem, QuestionAnswerItem, QuestionAnswerItem]
    | [
        QuestionAnswerItem,
        QuestionAnswerItem,
        QuestionAnswerItem,
        QuestionAnswerItem,
      ];
}

export interface QuestionAnswerItem {
  index: number;
  /**
   * @maxItems 4
   */
  selected?:
    | []
    | [string]
    | [string, string]
    | [string, string, string]
    | [string, string, string, string];
  other?: string | null;
}

export interface QuestionItem {
  question: string;
  header: string | null;
  /**
   * @minItems 2
   * @maxItems 4
   */
  options:
    | [QuestionOption, QuestionOption]
    | [QuestionOption, QuestionOption, QuestionOption]
    | [QuestionOption, QuestionOption, QuestionOption, QuestionOption];
  multi_select: boolean;
  allow_other: boolean;
}

export interface QuestionOption {
  label: string;
  description: string | null;
}

export interface QuestionPrompt {
  /**
   * @minItems 1
   * @maxItems 4
   */
  questions:
    | [QuestionItem]
    | [QuestionItem, QuestionItem]
    | [QuestionItem, QuestionItem, QuestionItem]
    | [QuestionItem, QuestionItem, QuestionItem, QuestionItem];
}

export interface RegisterBody {
  email: string;
  password: string;
}

export interface RegisterResponse {
  user: AuthUser;
}

export interface ResolveBody {
  response?: {
    [k: string]: unknown;
  };
  scope?: ("once" | "session") | null;
}

export interface ResolveResponse {
  interrupt: Interrupt;
  delivered: "waiter" | "resumed" | "recorded";
  resume_reason: string | null;
  resumed_calls: number;
}

export interface RunAccepted {
  run_id: string;
  thread_id: string;
  message_id: string;
  replayed: boolean;
}

export interface RunEventsPage {
  run_id: string;
  run_status: string;
  events: Event[];
  next_after_seq: number | null;
}

export interface RunView {
  id: string;
  thread_id: string;
  status:
    | "pending"
    | "running"
    | "awaiting_input"
    | "completed"
    | "failed"
    | "cancelled";
  model: string;
  agent_name: string | null;
  turn_count: number;
  max_turns: number;
  error_code: string | null;
  cancel_requested: boolean;
  config_version: number;
  started_at: string;
  finished_at: string | null;
  cost_usd: number;
  tokens: TokenTotals;
}

export interface SteerAccepted {
  run_id: string;
  thread_id: string;
  message_id: string;
  seq: number;
  run_status: string;
  replayed: boolean;
}

export interface SteerBody {
  content: string;
  client_msg_id?: string | null;
}

export interface SubagentFinishedPayload {
  run_id: string;
  agent: string;
  status: "completed" | "failed" | "cancelled" | "timeout";
  code: string | null;
  turns: number;
  total_tokens: number;
  waited_ms: number;
}

export interface SubagentStartedPayload {
  run_id: string;
  agent: string;
  call_id: string | null;
  depth: number;
  max_turns: number;
  deadline_s: number | null;
}

export interface ThreadDetail {
  id: string;
  title: string | null;
  model: string;
  permission_mode: string;
  temperature: number | null;
  status: "open" | "archived";
  created_at: string;
  updated_at: string;
  last_run_id: string | null;
  active_run: ActiveRunView | null;
  effective_permission_mode: string;
}

export interface ThreadListResponse {
  threads: ThreadView[];
  next_cursor: string | null;
}

export interface ThreadView {
  id: string;
  title: string | null;
  model: string;
  permission_mode: string;
  temperature: number | null;
  status: "open" | "archived";
  created_at: string;
  updated_at: string;
  last_run_id: string | null;
}

export interface TokenTotals {
  in_tok: number;
  out_tok: number;
  cache_read_tok: number;
}

export interface ToolArgsDeltaPayload {
  index: number;
  delta: string;
}

export interface ToolCallOutcomePayload {
  call_id: string;
  name: string;
  status: "completed" | "failed" | "denied" | "cancelled";
  chars: number;
  code:
    | (
        | "unknown_tool"
        | "disabled_tool"
        | "unimplemented_tool"
        | "args_not_json"
        | "args_not_object"
        | "args_too_large"
        | "args_invalid"
        | "denied"
        | "gate_error"
        | "hitl_unavailable"
        | "subagent_budget"
        | "timeout"
        | "handler_error"
        | "dispatcher_error"
        | "not_pending"
        | "replayed_call"
        | "run_invisible"
        | "not_wired"
        | "missing_result"
        | "sandbox_unavailable"
        | "sandbox_capacity"
        | "sandbox_daemon"
      )
    | null;
  preview: string | null;
  artifact_id: string | null;
}

export interface ToolCallStartedPayload {
  index: number;
  call_id: string | null;
  name: string | null;
}

export interface WorkspaceFileEntry {
  name: string;
  path: string;
  kind: "dir" | "file" | "symlink" | "other";
  size: number | null;
  mtime: string | null;
}

export interface WorkspaceFilePage {
  path: string;
  entries: WorkspaceFileEntry[];
  next_cursor: string | null;
}

export interface WorkspacePreview {
  path: string;
  kind: "text" | "image" | "binary";
  media_type: string;
  size: number;
  mtime: string | null;
  text: string | null;
}

export interface WorkspaceResetView {
  removed_entries: number;
  container: "disabled" | "stopped" | "absent" | "unknown";
  kept: string[];
}

export interface WorkspaceStateView {
  sandbox: "disabled" | "absent" | "running" | "stopped" | "unknown";
  image: string;
  network_mode: string;
  container_ref: string | null;
  idle_ttl_s: number;
  max_live_containers: number;
  root_exists: boolean;
}
