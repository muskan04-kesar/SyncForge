import { ArrowRight, Search } from "lucide-react";
import { useMemo, useState } from "react";
import type { SchemaMappingPlan, TargetFieldSpec } from "../types/syncforge";

interface MappingPlanTableProps {
  plan: SchemaMappingPlan | null;
  targetSchema: TargetFieldSpec[];
}

export function MappingPlanTable({ plan, targetSchema }: MappingPlanTableProps) {
  const [query, setQuery] = useState("");
  const [requiredOnly, setRequiredOnly] = useState(false);

  const requiredSet = useMemo(
    () =>
      new Set(targetSchema.filter((field) => field.required).map((field) => field.name)),
    [targetSchema]
  );

  const filteredMappings = useMemo(() => {
    if (!plan) return [];
    const q = query.trim().toLowerCase();
    return plan.mappings.filter((mapping) => {
      if (requiredOnly && !requiredSet.has(mapping.target_field)) return false;
      if (!q) return true;
      return (
        mapping.target_field.toLowerCase().includes(q) ||
        mapping.source_fields.some((s) => s.toLowerCase().includes(q)) ||
        mapping.transformation_rule.toLowerCase().includes(q)
      );
    });
  }, [plan, query, requiredOnly, requiredSet]);

  return (
    <section className="flex flex-col gap-3.5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">
            Autonomous Field Mapping Plan
          </h2>
          <p className="text-xs text-slate-500">
            Synthesized strictly from schema metadata &amp; structural format hints
          </p>
        </div>

        {plan && (
          <div className="flex items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter mappings..."
                className="w-40 rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-2.5 text-xs text-slate-800 placeholder:text-slate-400 focus:border-emerald-500 focus:bg-white focus:outline-none"
              />
            </div>

            <button
              type="button"
              onClick={() => setRequiredOnly((prev) => !prev)}
              className={`sf-btn rounded-lg border px-2.5 py-1.5 text-[11px] font-medium ${
                requiredOnly
                  ? "border-amber-300 bg-amber-50 text-amber-800"
                  : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50 hover:text-slate-900"
              }`}
            >
              Required Only
            </button>
          </div>
        )}
      </div>

      {!plan ? (
        <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 p-6 text-center text-xs text-slate-500">
          Run synthesis to inspect source &rarr; target transformation rules and confidence
          meters.
        </div>
      ) : (
        <>
          <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 bg-slate-50 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  <th className="px-3.5 py-2.5">Source &rarr; Target</th>
                  <th className="px-3.5 py-2.5">Transformation Rule</th>
                  <th className="px-3.5 py-2.5 text-right">Confidence</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredMappings.length === 0 ? (
                  <tr>
                    <td colSpan={3} className="px-3.5 py-5 text-center text-slate-500">
                      No mappings match the active filter.
                    </td>
                  </tr>
                ) : (
                  filteredMappings.map((mapping) => {
                    const pct = Math.round(mapping.confidence * 100);
                    const isRequired = requiredSet.has(mapping.target_field);
                    return (
                      <tr key={mapping.target_field} className="hover:bg-slate-50/70">
                        <td className="px-3.5 py-2.5 align-top">
                          <div className="flex flex-wrap items-center gap-1.5 font-mono">
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-slate-700">
                              {mapping.source_fields.join(" + ") || "(derived)"}
                            </span>
                            <ArrowRight className="h-3.5 w-3.5 text-slate-400" />
                            <span className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-800">
                              {mapping.target_field}
                            </span>
                            {isRequired && (
                              <span className="rounded border border-amber-200 bg-amber-50 px-1 py-0.2 text-[9px] font-semibold uppercase text-amber-800">
                                req
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-3.5 py-2.5 align-top text-slate-700">
                          {mapping.transformation_rule}
                        </td>
                        <td className="px-3.5 py-2.5 text-right align-top font-mono">
                          <div className="inline-flex items-center gap-2">
                            <div className="hidden h-1.5 w-14 overflow-hidden rounded-full bg-slate-200 sm:block">
                              <div
                                className={`h-full rounded-full ${
                                  pct >= 90
                                    ? "bg-emerald-500"
                                    : pct >= 75
                                      ? "bg-sky-500"
                                      : "bg-amber-500"
                                }`}
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                            <span
                              className={`inline-block w-10 text-right text-[11px] font-semibold tabular-nums ${
                                pct >= 90
                                  ? "text-emerald-700"
                                  : pct >= 75
                                    ? "text-sky-700"
                                    : "text-amber-700"
                              }`}
                            >
                              {pct}%
                            </span>
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          {(plan.notes || plan.unmapped_source_fields.length > 0) && (
            <div className="flex flex-col gap-1.5 rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-600">
              {plan.notes && (
                <p>
                  <span className="font-semibold text-slate-800">Agent Notes:</span>{" "}
                  {plan.notes}
                </p>
              )}
              {plan.unmapped_source_fields.length > 0 && (
                <p>
                  <span className="font-semibold text-slate-800">
                    Unmapped Source Fields:
                  </span>{" "}
                  <span className="font-mono text-slate-600">
                    {plan.unmapped_source_fields.join(", ")}
                  </span>
                </p>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
