import type { OnboardingPreset } from "../types/syncforge";

export const ONBOARDING_PRESETS: OnboardingPreset[] = [
  {
    id: "fintech-erp",
    category: "Fintech and ERP",
    label: "NetSuite invoices to Stripe ledger",
    subtitle: "Currency strings, Decimal ROUND_HALF_UP cents, ISO dates and segment tags",
    request: {
      tenant_id: "acme-fintech",
      source_name: "netsuite_invoices",
      target_name: "stripe_ledger",
      entrypoint: "transform",
      source_schema: [
        {
          name: "invoice_ref",
          inferred_type: "string",
          description: "ERP invoice reference ID",
        },
        {
          name: "customer_name",
          inferred_type: "string",
          description: "Customer legal name (may have extra whitespace)",
        },
        {
          name: "billing_email",
          inferred_type: "string",
          description: "Accounts payable email address",
        },
        {
          name: "subtotal_usd",
          inferred_type: "string",
          description: "Invoice subtotal in USD",
        },
        {
          name: "tax_usd",
          inferred_type: "string",
          description: "Tax amount in USD (requires ROUND_HALF_UP to cents)",
        },
        {
          name: "issued_date",
          inferred_type: "string",
          description: "Invoice issue date in YYYY-MM-DD",
        },
        {
          name: "segment_tags",
          inferred_type: "array",
          description: "Raw ERP customer classification tags",
        },
      ],
      target_schema: [
        {
          name: "invoice_id",
          field_type: "string",
          required: true,
          description: "Normalized invoice identifier",
        },
        {
          name: "account_holder",
          field_type: "string",
          required: true,
          description: "Trimmed customer legal name",
        },
        {
          name: "billing_email",
          field_type: "string",
          required: true,
          description: "Trimmed lowercased billing email",
        },
        {
          name: "total_cents",
          field_type: "integer",
          required: true,
          description: "Subtotal + tax converted to integer USD cents using Decimal ROUND_HALF_UP",
        },
        {
          name: "fiscal_year",
          field_type: "integer",
          required: true,
          description: "4-digit fiscal year from issued_date",
        },
        {
          name: "tags",
          field_type: "array",
          required: false,
          description: "Sorted deduplicated lowercased trimmed tags",
        },
      ],
      sample_rows: [
        {
          invoice_ref: "INV-2026-001",
          customer_name: "  Helios Capital Partners  ",
          billing_email: "  AP@HELIOSCAP.COM ",
          subtotal_usd: "1499.95",
          tax_usd: "119.995",
          issued_date: "2026-12-05",
          segment_tags: ["Enterprise", " fintech ", "enterprise"],
        },
        {
          invoice_ref: "INV-2026-002",
          customer_name: "Northstar Treasury",
          billing_email: "billing@northstar.io",
          subtotal_usd: "250.00",
          tax_usd: "20.00",
          issued_date: "2025-11-18",
          segment_tags: ["MidMarket", "B2B "],
        },
      ],
    },
  },
  {
    id: "logistics",
    category: "Logistics",
    label: "Freight manifest to Flexport",
    subtitle: "Weight unit scaling, tracking normalization, ISO timestamps and hazmat flags",
    request: {
      tenant_id: "pacific-freight",
      source_name: "freight_manifest",
      target_name: "flexport_shipment",
      entrypoint: "transform",
      source_schema: [
        {
          name: "waybill_no",
          inferred_type: "string",
          description: "Carrier air waybill tracking number",
        },
        {
          name: "ops_contact_email",
          inferred_type: "string",
          description: "Dispatcher email address",
        },
        {
          name: "declared_value_usd",
          inferred_type: "string",
          description: "Declared customs value in USD",
        },
        {
          name: "gross_weight_kg",
          inferred_type: "string",
          description: "Shipment gross weight in kilograms",
        },
        {
          name: "dispatch_ts",
          inferred_type: "string",
          description: "ISO-8601 dispatch timestamp",
        },
        {
          name: "hazmat_flag",
          inferred_type: "string",
          description: "Hazardous material indicator (YES/NO)",
        },
        {
          name: "route_codes",
          inferred_type: "array",
          description: "Airport or port transit hub codes",
        },
      ],
      target_schema: [
        {
          name: "shipment_id",
          field_type: "string",
          required: true,
          description: "Uppercased trimmed air waybill identifier",
        },
        {
          name: "ops_email",
          field_type: "string",
          required: true,
          description: "Normalized lowercased dispatcher email",
        },
        {
          name: "declared_cents",
          field_type: "integer",
          required: true,
          description: "Declared customs value in integer USD cents using Decimal ROUND_HALF_UP",
        },
        {
          name: "weight_grams",
          field_type: "integer",
          required: true,
          description: "Weight converted from kg to integer grams",
        },
        {
          name: "dispatch_date",
          field_type: "string",
          required: true,
          description: "YYYY-MM-DD date portion extracted from dispatch_ts",
        },
        {
          name: "is_hazmat",
          field_type: "boolean",
          required: true,
          description: "Boolean hazmat indicator",
        },
        {
          name: "hubs",
          field_type: "array",
          required: false,
          description: "Sorted unique uppercased trimmed hub codes",
        },
      ],
      sample_rows: [
        {
          waybill_no: " awb-884210 ",
          ops_contact_email: "  DISPATCH@PACIFICFREIGHT.COM",
          declared_value_usd: "4200.50",
          gross_weight_kg: "18.75",
          dispatch_ts: "2026-12-05T14:30:00Z",
          hazmat_flag: "YES",
          route_codes: [" lax ", "SFO", "LAX"],
        },
        {
          waybill_no: "AWB-884211",
          ops_contact_email: "ops@pacificfreight.com",
          declared_value_usd: "980.00",
          gross_weight_kg: "5.2",
          dispatch_ts: "2026-12-04T09:15:00Z",
          hazmat_flag: "no",
          route_codes: ["SEA", "anc "],
        },
      ],
    },
  },
  {
    id: "hrtech",
    category: "HR and directory",
    label: "Workday roster to Rippling",
    subtitle: "Employee directory formatting, salary precision and department deduplication",
    request: {
      tenant_id: "veridian-hr",
      source_name: "workday_roster",
      target_name: "rippling_directory",
      entrypoint: "transform",
      source_schema: [
        {
          name: "emp_badge",
          inferred_type: "string",
          description: "Employee badge ID",
        },
        {
          name: "legal_name",
          inferred_type: "string",
          description: "Employee full legal name",
        },
        {
          name: "work_email",
          inferred_type: "string",
          description: "Corporate email address",
        },
        {
          name: "annual_salary_usd",
          inferred_type: "string",
          description: "Base annual salary in USD",
        },
        {
          name: "hire_date",
          inferred_type: "string",
          description: "Employee start date (YYYY-MM-DD)",
        },
        {
          name: "dept_labels",
          inferred_type: "array",
          description: "Department & cost-center tags",
        },
      ],
      target_schema: [
        {
          name: "employee_id",
          field_type: "string",
          required: true,
          description: "Trimmed employee identifier",
        },
        {
          name: "display_name",
          field_type: "string",
          required: true,
          description: "Trimmed employee full name",
        },
        {
          name: "email",
          field_type: "string",
          required: true,
          description: "Trimmed lowercased corporate email",
        },
        {
          name: "annual_comp_cents",
          field_type: "integer",
          required: true,
          description: "Base annual compensation in integer USD cents using Decimal ROUND_HALF_UP",
        },
        {
          name: "hire_year",
          field_type: "integer",
          required: true,
          description: "4-digit hire year",
        },
        {
          name: "departments",
          field_type: "array",
          required: false,
          description: "Sorted unique lowercased department tags",
        },
      ],
      sample_rows: [
        {
          emp_badge: "EMP-409",
          legal_name: "  Muskan Kesarwani  ",
          work_email: " MUSKAN.K@VERIDIAN.IO ",
          annual_salary_usd: "145000.50",
          hire_date: "2024-03-18",
          dept_labels: ["Platform", " Security ", "platform"],
        },
        {
          emp_badge: "EMP-410",
          legal_name: "Alan Turing",
          work_email: "alan@veridian.io",
          annual_salary_usd: "160000.00",
          hire_date: "2023-09-01",
          dept_labels: ["Research", "ai"],
        },
      ],
    },
  },
];
