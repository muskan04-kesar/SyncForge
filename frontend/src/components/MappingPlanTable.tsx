import { Search } from "lucide-react";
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

  if (!plan) {
    return null;
  }

  return (
    <section className="flex min-w-0 flex-col gap-3.5 rounded-[2px] border border-[rgba(23,25,28,0.18)] bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-sans text-sm font-semibold text-[#17191C]">
            Field mapping plan
          </h2>
          <p className="text-xs text-[rgba(23,25,28,0.68)]">
            Generated from headers and inferred structural hints
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search
              className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[rgba(23,25,28,0.5)]"
              aria-hidden="true"
            />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter fields..."
              className="w-36 rounded-[2px] border border-[rgba(23,25,28,0.2)] bg-[#F6F7F5] py-1 pl-8 pr-2.5 text-xs text-[#17191C] placeholder:text-[rgba(23,25,28,0.45)] focus:border-[#17191C] focus:bg-white focus:outline-none sm:w-44"
            />
          </div>

          <button
            type="button"
            onClick={() => setRequiredOnly((prev) => !prev)}
            className={`sf-btn rounded-[6px] border px-2.5 py-1 text-xs font-medium ${
              requiredOnly
                ? "border-[#9A3412] bg-[#FFFBEB] text-[#9A3412]"
                : "border-[rgba(23,25,28,0.2)] bg-white text-[rgba(23,25,28,0.75)] hover:text-[#17191C]"
            }`}
          >
            Required only
          </button>
        </div>
      </div>

      <div className="w-full overflow-x-auto rounded-[2px] border border-[rgba(23,25,28,0.14)]">
        <table className="w-full min-w-[520px] border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-[rgba(23,25,28,0.14)] bg-[#F6F7F5] text-[#17191C]">
              <th className="px-3.5 py-2.5 font-semibold">Source to target</th>
              <th className="px-3.5 py-2.5 font-semibold">Transformation rule</th>
              <th className="px-3.5 py-2.5 text-right font-semibold">Confidence</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[rgba(23,25,28,0.1)]">
            {filteredMappings.length === 0 ? (
              <tr>
                <td colSpan={3} className="px-3.5 py-5 text-center text-[rgba(23,25,28,0.62)]">
                  No fields match the filter.
                </td>
              </tr>
            ) : (
              filteredMappings.map((mapping) => {
                const pct = Math.round(mapping.confidence * 100);
                const isRequired = requiredSet.has(mapping.target_field);
                return (
                  <tr key={mapping.target_field}>
                    <td className="px-3.5 py-2.5 align-top">
                      <div className="flex flex-wrap items-baseline gap-1.5 font-mono text-xs">
                        <span className="text-[rgba(23,25,28,0.72)]">
                          {mapping.source_fields.join(" + ") || "(derived)"}
                        </span>
                        <span className="text-[rgba(23,25,28,0.45)]">-&gt;</span>
                        <span className="whitespace-nowrap font-semibold text-[#17191C]">
                          {mapping.target_field}
                        </span>
                        {isRequired && (
                          <span className="whitespace-nowrap rounded-[2px] border border-[#9A3412] bg-[#FFFBEB] px-1 text-[11px] font-medium text-[#9A3412]">
                            required
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-3.5 py-2.5 align-top text-[rgba(23,25,28,0.82)]">
                      {mapping.transformation_rule}
                    </td>
                    <td className="px-3.5 py-2.5 text-right align-top font-mono text-xs font-medium text-[#17191C] tabular-nums">
                      {pct}%
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {(plan.notes || plan.unmapped_source_fields.length > 0) && (
        <div className="flex flex-col gap-1 border-t border-[rgba(23,25,28,0.12)] pt-3 text-xs text-[rgba(23,25,28,0.72)]">
          {plan.notes && (
            <p>
              <strong className="font-medium text-[#17191C]">Notes:</strong> {plan.notes}
            </p>
          )}
          {plan.unmapped_source_fields.length > 0 && (
            <p>
              <strong className="font-medium text-[#17191C]">Unmapped columns:</strong>{" "}
              <span className="font-mono">{plan.unmapped_source_fields.join(", ")}</span>
            </p>
          )}
        </div>
      )}
    </section>
  );
}
