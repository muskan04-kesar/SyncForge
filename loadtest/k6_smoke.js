import http from "k6/http";
import { check, sleep } from "k6";
import { Rate, Counter } from "k6/metrics";

const unexpectedErrors = new Rate("unexpected_errors");
const status200 = new Counter("http_status_200");
const status429 = new Counter("http_status_429");
const status5xx = new Counter("http_status_5xx");

export const options = {
  insecureSkipTLSVerify: true,
  vus: __ENV.K6_VUS ? parseInt(__ENV.K6_VUS, 10) : 20,
  duration: __ENV.K6_DURATION || "2m",
  thresholds: {
    unexpected_errors: ["rate<0.01"],
    http_req_duration: ["p(95)<5000"],
  },
};

const BASE_URL = __ENV.BASE_URL || "https://localhost";

const GENERATE_PAYLOAD = {
  tenant_id: "loadtest-org",
  source_name: "messy_csv_01",
  target_name: "canonical_customer",
  entrypoint: "transform",
  source_schema: [
    { name: "customer_id", inferred_type: "string", description: "" },
    { name: "full_name", inferred_type: "string", description: "" },
    { name: "email", inferred_type: "string", description: "" },
    { name: "phone", inferred_type: "string", description: "" },
    { name: "signup_date", inferred_type: "string", description: "" },
    { name: "plan", inferred_type: "string", description: "" },
    { name: "mrr", inferred_type: "decimal", description: "" },
    { name: "active", inferred_type: "boolean", description: "" },
    { name: "country", inferred_type: "string", description: "" },
  ],
  target_schema: [
    { name: "customer_id", field_type: "string", required: true, primary_key: true, description: "8-char ID" },
    { name: "full_name", field_type: "string", required: true, description: "Full name" },
    { name: "email", field_type: "string", required: true, description: "Lowercase email" },
    { name: "phone", field_type: "string", required: true, description: "E.164 phone" },
    { name: "signup_date", field_type: "string", required: true, description: "ISO date" },
    { name: "plan", field_type: "string", required: true, description: "Title case tier" },
    { name: "mrr", field_type: "decimal", required: true, description: "Decimal ROUND_HALF_UP" },
    { name: "active", field_type: "boolean", required: true, description: "Boolean" },
    { name: "country", field_type: "string", required: true, description: "Country" },
  ],
  sample_rows: [
    {
      customer_id: "42",
      full_name: "  Alice Smith ",
      email: "ALICE@EXAMPLE.COM",
      phone: "+1-415-555-0101",
      signup_date: "18/05/2024",
      plan: "enterprise",
      mrr: "$1,250.50",
      active: "yes",
      country: "USA",
    },
    {
      customer_id: "00000043",
      full_name: "Bob Jones",
      email: "bob@example.com",
      phone: "+1-415-555-0102",
      signup_date: "2024-06-01",
      plan: "pro",
      mrr: "299.00",
      active: "true",
      country: "UK",
    },
  ],
};

function recordStatus(res, allow429) {
  if (res.status === 200) {
    status200.add(1);
    unexpectedErrors.add(0);
    return;
  }
  if (allow429 && res.status === 429) {
    status429.add(1);
    unexpectedErrors.add(0);
    return;
  }
  if (res.status >= 500 || res.status === 0) {
    status5xx.add(1);
  }
  unexpectedErrors.add(1);
}

export function setup() {
  const healthRes = http.get(`${BASE_URL}/health`);
  check(healthRes, { "setup /health 200": (r) => r.status === 200 });

  const genRes = http.post(`${BASE_URL}/api/v1/connectors/generate`, JSON.stringify(GENERATE_PAYLOAD), {
    headers: { "Content-Type": "application/json" },
    timeout: "30s",
  });
  check(genRes, { "setup /generate 200": (r) => r.status === 200 });
  const parsed = genRes.json();
  if (!parsed || !parsed.generated_code || !parsed.connector_token) {
    throw new Error(`Setup failed to mint connector_token: ${genRes.body}`);
  }
  return {
    code: parsed.generated_code,
    token: parsed.connector_token,
    entrypoint: parsed.entrypoint || "transform",
    isBatch: parsed.generated_code.includes(`def ${parsed.entrypoint || "transform"}(rows`),
    row: GENERATE_PAYLOAD.sample_rows[0],
  };
}

export default function (data) {
  const selector = __ITER % 5;

  if (selector === 0) {
    const h = http.get(`${BASE_URL}/health`, { timeout: "5s" });
    check(h, { "health ok": (r) => r.status === 200 });
    recordStatus(h, false);
  } else if (selector === 1 || selector === 2) {
    const g = http.post(
      `${BASE_URL}/api/v1/connectors/generate`,
      JSON.stringify(GENERATE_PAYLOAD),
      { headers: { "Content-Type": "application/json" }, timeout: "15s" }
    );
    check(g, { "generate 200 or backpressure": (r) => r.status === 200 || r.status === 429 });
    recordStatus(g, true);
  } else {
    const sbxBody = {
      code: data.code,
      connector_token: data.token,
      entrypoint: data.entrypoint,
    };
    if (data.isBatch) {
      sbxBody.rows = [data.row];
    } else {
      sbxBody.payload = data.row;
    }
    const s = http.post(
      `${BASE_URL}/test-sandbox`,
      JSON.stringify(sbxBody),
      { headers: { "Content-Type": "application/json" }, timeout: "15s" }
    );
    check(s, { "sandbox 200 or 429": (r) => r.status === 200 || r.status === 429 });
    recordStatus(s, true);
  }

  sleep(0.25);
}
