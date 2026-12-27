"use client";

export interface TraceStep {
  id: number;
  label: string;
  status: "running" | "done";
  detail?: string | null;
}

export default function TraceList({ steps }: { steps: TraceStep[] }) {
  if (!steps.length) return null;
  return (
    <ol className="mb-2 space-y-1">
      {steps.map((step) => (
        <li key={step.id} className="flex items-start gap-2 text-xs text-stone-500">
          <span className="mt-[3px]">
            {step.status === "running" ? (
              <span className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-brand-400 border-t-transparent" />
            ) : (
              <span className="text-green-600">✓</span>
            )}
          </span>
          <span>
            {step.label}
            {step.detail ? <span className="text-stone-400"> — {step.detail}</span> : null}
          </span>
        </li>
      ))}
    </ol>
  );
}
