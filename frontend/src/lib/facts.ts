import factsRaw from "../data/facts.json";

export interface SyncForgeFacts {
  billing_live: boolean;
  pilot_export_count: number;
  pilot_email: string;
  github_url: string;
  backend_test_count: number;
  stdlib_modules: string[];
  stdlib_module_count: number;
  sandbox_helpers: string[];
  sandbox_helper_count: number;
  max_code_bytes: number;
  max_ast_nodes: number;
  free_daily_runs_per_ip: number;
  rate_limit_max_requests: number;
  rate_limit_window_seconds: number;
  max_repair_attempts: number;
  sandbox_timeout_default_seconds: number;
  cache_ttl_seconds: number;
  sandbox_memory_mb: number;
  sandbox_pids_limit: number;
  sandbox_max_batch_rows: number;
  max_client_upload_mib: number;
  max_extracted_sample_rows: number;
  eval_file_count: number;
  eval_total_cells: number;
  eval_results_mode: string;
  eval_results_accuracy_pct: number;
  eval_results_first_try_pct: number;
  eval_results_pii_leaks: number;
  eval_baseline_mode?: string;
  eval_baseline_accuracy_pct?: number;
  eval_baseline_first_try_pct?: number;
  eval_baseline_pii_leaks?: number;
}

export const SYNCFORGE_FACTS: SyncForgeFacts = factsRaw;
