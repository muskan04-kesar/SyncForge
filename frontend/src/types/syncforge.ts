export type FieldType =
  | "string"
  | "integer"
  | "number"
  | "boolean"
  | "array"
  | "object"
  | "datetime"
  | "decimal"
  | "null";

export const FIELD_TYPES: FieldType[] = [
  "string",
  "integer",
  "number",
  "boolean",
  "array",
  "object",
  "datetime",
  "decimal",
  "null",
];

export interface SourceFieldSpec {
  name: string;
  inferred_type: string;
  sample_values?: unknown[];
  description?: string;
}

export interface TargetFieldSpec {
  name: string;
  field_type: FieldType;
  required: boolean;
  primary_key?: boolean;
  description?: string;
}

export interface FieldMappingDecision {
  target_field: string;
  source_fields: string[];
  transformation_rule: string;
  confidence: number;
  strategy?: string | null;
  select_by?: string | null;
}

export interface SchemaMappingPlan {
  mappings: FieldMappingDecision[];
  unmapped_source_fields: string[];
  records_path?: string | null;
  notes: string;
}

export interface FlagRecord {
  row_index: number;
  column: string;
  reason_code: string;
}

export interface DroppedRowRecord {
  row_index: number;
  reason_code: string;
}

export type VerificationStage =
  | "llm_output"
  | "preflight"
  | "ast_guard"
  | "sandbox_timeout"
  | "sandbox_execution"
  | "output_contract"
  | "data_integrity"
  | "passed";

export interface VerificationAttemptRecord {
  attempt: number;
  stage: VerificationStage;
  passed: boolean;
  failure_class?: string | null;
  error_summary: string | null;
  duration_ms: number | null;
}

export interface ConnectorGenerateRequest {
  tenant_id: string;
  source_name: string;
  target_name: string;
  source_schema: SourceFieldSpec[];
  target_schema: TargetFieldSpec[];
  sample_rows: Record<string, unknown>[];
  entrypoint: string;
}

export interface TokenUsageMetrics {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface RunMetrics {
  attempts: number;
  failure_classes_per_attempt: string[];
  tokens: TokenUsageMetrics;
  latency_ms: number;
  cache_hit: boolean;
}

export interface ConnectorGenerateResponse {
  status: "verified" | "verified_with_flags" | "failed";
  tenant_id: string;
  source_name: string;
  target_name: string;
  entrypoint: string;
  attempts: number;
  mapping_plan: SchemaMappingPlan | null;
  generated_code: string;
  sample_outputs: Record<string, unknown>[];
  summary_rows?: Record<string, unknown>[];
  flags?: FlagRecord[];
  dropped_rows?: DroppedRowRecord[];
  flagged_fraction?: Record<string, number>;
  attempt_history: VerificationAttemptRecord[];
  schema_fingerprint?: string | null;
  connector_token?: string | null;
  cache_hit?: boolean;
  metrics?: RunMetrics;
  error: string | null;
}

export interface SandboxTestRequest {
  code: string;
  connector_token: string;
  payload?: Record<string, unknown>;
  rows?: Record<string, unknown>[];
  entrypoint?: string;
  timeout_seconds?: number;
}

export interface SandboxExecutionResult {
  success: boolean;
  output: Record<string, unknown> | null;
  error: string | null;
  error_type: string | null;
  duration_ms: number;
  container_id: string;
  stdout_log: string;
}

export interface SandboxTestResponse {
  status: string;
  sanitized: boolean;
  ast_verified: boolean;
  ast_node_count: number;
  execution: SandboxExecutionResult;
}

export interface HealthResponse {
  status: string;
  service: string;
  security_gates: Record<string, string>;
  docker_available: boolean;
  test_sandbox_enabled?: boolean;
}

export interface SyncForgeErrorDetail {
  error_type?: string;
  reason?: string;
  field?: string;
  rule?: string;
  lineno?: number;
  col_offset?: number;
  message?: string;
  retry_after_seconds?: number;
  daily_limit?: number;
  remaining?: number;
}

export interface OnboardingPreset {
  id: string;
  category: string;
  label: string;
  subtitle: string;
  request: ConnectorGenerateRequest;
}

export interface StructuralProfileField {
  field_name: string;
  inferred_type: string;
  observed_types: string[];
  nullable: boolean;
  format_hints: string[];
}

export interface RunHistoryEntry {
  id: string;
  timestamp: string;
  label: string;
  request: ConnectorGenerateRequest;
  response: ConnectorGenerateResponse;
}
