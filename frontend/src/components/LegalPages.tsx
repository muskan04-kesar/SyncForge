import { SYNCFORGE_FACTS } from "../lib/facts";
import type { AppRoute } from "./Header";

interface LegalPageProps {
  route: "/privacy" | "/terms" | "/security" | "/data-retention";
  onNavigate: (route: AppRoute, sectionId?: string) => void;
}

export function LegalPage({ route, onNavigate }: LegalPageProps) {
  const facts = SYNCFORGE_FACTS;

  const content: Record<
    LegalPageProps["route"],
    { title: string; summary: string; sections: Array<{ heading: string; body: string }> }
  > = {
    "/privacy": {
      title: "Privacy notice",
      summary:
        "How browser-parsed schemas, sample rows, and IP rate-limit counters behave in this demo environment.",
      sections: [
        {
          heading: "What leaves your browser",
          body: `Dropping a .csv or .json file under ${facts.max_client_upload_mib} MiB parses the table inside browser memory and extracts up to ${facts.max_extracted_sample_rows} sample rows. When you click Generate connector, your browser sends column headers, target schemas, descriptions, and those extracted sample rows to the SyncForge API.`,
        },
        {
          heading: "What reaches Google Gemini",
          body: "Before calling Gemini, the backend builds a structural profile containing paths, inferred types, regex format classes, presence rates, uniqueness ratios, and header names. Headers matching value patterns (email, phone, PAN, Aadhaar, numeric runs, or dates) are replaced with safe placeholder names, and ValueCanaryIndex blocks prompts if an exact extracted cell value appears.",
        },
        {
          heading: "IP hashing in rate limits and telemetry",
          body: "Daily generation quotas and per-minute rate limits store client IPs in Redis keys scoped to the UTC day or sliding window. Structured JSON logs emitted by backend/app/observability.py record SHA-256 12-character prefixes of client IPs, never unhashed client IPs or raw cell values.",
        },
        {
          heading: "Demo warning and hosting unknowns",
          body: `Self-serve user accounts and billing are not active (billing_live is ${String(facts.billing_live)}). Do not upload regulated or real production customer exports to this public demo. Third-party Gemini retention and CDN/proxy access logging depend on how the instance operator configures hosting.`,
        },
      ],
    },
    "/terms": {
      title: "Terms of evaluation",
      summary:
        "Conditions governing access to the SyncForge demo workbench and pilot onboarding engagements.",
      sections: [
        {
          heading: "Demo sandbox usage",
          body: `Public API evaluation is capped at ${facts.free_daily_runs_per_ip} connector generations per client IP per UTC day and ${facts.rate_limit_max_requests} requests per ${facts.rate_limit_window_seconds} seconds. Generated Python functions are intended for engineering inspection before production deployment.`,
        },
        {
          heading: "No self-serve billing or SLA yet",
          body: `Paid subscriptions and customer logins do not exist in this codebase (billing_live: ${String(facts.billing_live)}). Pilot runs covering ${facts.pilot_export_count} customer exports are arranged directly by email (${facts.pilot_email}) under written terms agreed prior to sharing real exports.`,
        },
        {
          heading: "Acceptable inputs",
          body: "Do not send credentials, payment card numbers, government IDs, or unauthorized third-party personal data into the public sample workbench.",
        },
      ],
    },
    "/security": {
      title: "Security architecture",
      summary:
        "Code-enforced boundaries separating untrusted inputs, synthesized Python, and container execution.",
      sections: [
        {
          heading: "Layer 1 — Input sanitizer",
          body: "All tenant slugs, entrypoints, headers, and sample payloads undergo strict ASCII/NFKC identifier checks, control/bidi character filtering, and forbidden prototype-pollution / NoSQL operator rejection before compilation or container dispatch.",
        },
        {
          heading: "Layer 2 — Default-deny AST verification",
          body: `Before Docker starts, backend/app/security/ast_guard.py restricts generated transforms to ${facts.stdlib_module_count} standard-library modules (${facts.stdlib_modules.join(", ")}) and ${facts.sandbox_helper_count} read-only sandbox helpers (${facts.sandbox_helpers.join(", ")}). Class definitions, loops over unbounded conditions, eval/exec, reflection attributes, and non-allowlisted imports fail closed.`,
        },
        {
          heading: "Layer 3 — Isolated runner and ephemeral containers",
          body: `In production Compose, the public API container has no Docker binary and no docker.sock mount. Verified execution jobs go over an internal bridge network with bearer authentication to sandbox-runner, which spawns digest-pinned ephemeral containers with --network=none, --read-only, --cap-drop=ALL, UID 65532, ${facts.sandbox_pids_limit} PIDs, ${facts.sandbox_memory_mb} MB RAM, and a ${facts.sandbox_timeout_default_seconds}s default deadline.`,
        },
        {
          heading: "Verified test and eval status",
          body: `The backend test suite collects ${facts.backend_test_count} tests. Deterministic evaluation across ${facts.eval_file_count} messy test files reports ${facts.eval_results_accuracy_pct}% cell accuracy (${facts.eval_results_pii_leaks} canary leaks). Keep in mind live Gemini synthesis varies across unseen schemas.`,
        },
      ],
    },
    "/data-retention": {
      title: "Data retention disclosure",
      summary:
        "Line-by-line summary of what SyncForge keeps in memory, Redis, caches, logs, and containers.",
      sections: [
        {
          heading: "Sample rows (sample_rows)",
          body: "Held in FastAPI request state during pipeline execution and streamed via stdin into the ephemeral Docker container. SyncForge uses no relational database and never writes sample_rows to disk or VerifiedCodeCache (_assert_no_raw_data_keys blocks raw sample keys at cache write time). Note that the direct HTTP response returns sample_outputs and truncated sandbox stdout/errors back to your browser.",
        },
        {
          heading: "Verified code fingerprint cache (Redis)",
          body: `When verification succeeds, VerifiedCodeCache stores the structural schema SHA-256 fingerprint, mapping_plan, and generated Python code in Redis with a ${facts.cache_ttl_seconds}-second TTL so matching schemas can skip repeated LLM synthesis. Raw customer cell values are excluded.`,
        },
        {
          heading: "Rate limits, daily spend, and telemetry logs",
          body: "Sliding-window rate-limit timestamps expire after the 60s window; daily quota and daily USD spend keys expire at the next 00:00 UTC boundary. syncforge.telemetry structured logs contain status, attempt counts, token totals, cache hit flags, latency, and hashed IPs only.",
        },
        {
          heading: "Claims we cannot verify from application code",
          body: "Host HTTP server access logs (Uvicorn, Caddy, Vercel) and third-party API retention at Google Gemini or an upstream reverse proxy such as Cloudflare depend on the operator's infrastructure configuration outside this repository.",
        },
      ],
    },
  };

  const doc = content[route];

  return (
    <main className="mx-auto max-w-[1360px] px-4 py-12 sm:px-6 lg:px-8">
      <div className="max-w-[68ch]">
        <button
          type="button"
          onClick={() => onNavigate("/")}
          className="sf-btn text-sm font-medium text-[rgba(23,25,28,0.72)] underline decoration-[rgba(23,25,28,0.3)] underline-offset-4 hover:text-[#17191C]"
        >
          Back to overview
        </button>

        <h1 className="mt-6 text-3xl font-medium tracking-[-0.025em] text-[#17191C] sm:text-4xl">
          {doc.title}
        </h1>
        <p className="mt-3 text-base leading-relaxed text-[rgba(23,25,28,0.75)]">
          {doc.summary}
        </p>

        <div className="mt-8 divide-y divide-[rgba(23,25,28,0.14)] border-y border-[rgba(23,25,28,0.14)] bg-white px-5 py-2 rounded-[2px]">
          {doc.sections.map((section) => (
            <section key={section.heading} className="py-5">
              <h2 className="font-sans text-base font-semibold text-[#17191C]">
                {section.heading}
              </h2>
              <p className="mt-2 text-sm leading-relaxed text-[rgba(23,25,28,0.78)]">
                {section.body}
              </p>
            </section>
          ))}
        </div>

        <div className="mt-8 flex flex-wrap gap-3">
          <button
            type="button"
            onClick={() => onNavigate("/workbench")}
            className="sf-btn rounded-[6px] bg-[#17191C] px-4 py-2 text-sm font-medium text-white hover:bg-black"
          >
            Try a sample export
          </button>
          <a
            href={`mailto:${facts.pilot_email}?subject=SyncForge%20Pilot%20Request`}
            className="sf-btn rounded-[6px] border border-[rgba(23,25,28,0.22)] bg-white px-4 py-2 text-sm font-medium text-[#17191C] hover:border-[rgba(23,25,28,0.4)]"
          >
            Book a pilot
          </a>
        </div>
      </div>
    </main>
  );
}
