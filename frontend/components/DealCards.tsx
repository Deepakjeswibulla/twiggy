"use client";

import { useState } from "react";
import { Deal, DealsResult, inr } from "@/lib/api";

export default function DealCards({
  deals,
  onReplace,
  busy,
}: {
  deals: DealsResult;
  onReplace: (deal: Deal) => void;
  busy?: boolean;
}) {
  const [dismissed, setDismissed] = useState<number[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  if (!deals.deals.length) return null;

  return (
    <div className="mt-3 space-y-3">
      <div className="text-xs font-semibold uppercase tracking-wide text-stone-500">Genie Smart Deals · value optimizer</div>
      {deals.deals.map((deal, index) => {
        if (dismissed.includes(index)) return null;
        const expanded = open === index;
        return (
          <div key={`${deal.dish.dish_id}-${index}`} className="rounded-2xl border border-brand-200 bg-brand-50/40 p-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-xl bg-white p-3">
                <div className="text-[11px] uppercase tracking-wide text-stone-400">Current choice</div>
                <div className="mt-1 font-medium">{deals.reference.dish.name}</div>
                <div className="text-sm text-stone-600">
                  {inr(deals.reference.dish.price)} · {deals.reference.restaurant.name}
                </div>
                <div className="text-xs text-stone-500">
                  Rating {deals.reference.dish.rating} · ETA {deals.reference.eta_minutes} min
                </div>
              </div>
              <div className="rounded-xl border border-brand-300 bg-white p-3">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] uppercase tracking-wide text-brand-600">{deal.kind_label}</span>
                  <span className="chip bg-green-100 text-green-700">save {inr(deal.price_difference_per_unit)}</span>
                </div>
                <div className="mt-1 font-medium">{deal.dish.name}</div>
                <div className="text-sm text-stone-600">
                  {inr(deal.dish.price)} · {deal.restaurant.name}
                </div>
                <div className="text-xs text-stone-500">
                  Rating {deal.dish.rating} · ETA {deal.dish.eta_minutes} min
                  {deal.requires_restaurant_switch ? " · different restaurant" : ""}
                </div>
              </div>
            </div>

            <ul className="mt-2 space-y-0.5 text-xs text-stone-700">
              {deal.reasons.map((reason, i) => (
                <li key={i}>✓ {reason}</li>
              ))}
              {expanded &&
                deal.caveats.map((caveat, i) => (
                  <li key={`c-${i}`} className="text-stone-500">
                    ⚠ {caveat}
                  </li>
                ))}
            </ul>

            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button className="btn-secondary px-3 py-1.5 text-xs" onClick={() => setDismissed([...dismissed, index])}>
                Keep original
              </button>
              <button
                className="btn-secondary px-3 py-1.5 text-xs"
                onClick={() => setOpen(expanded ? null : index)}
              >
                {expanded ? "Hide details" : "Compare details"}
              </button>
              <button
                className="btn-primary px-3 py-1.5 text-xs"
                disabled={busy}
                onClick={() => onReplace(deal)}
              >
                Replace with alternative
              </button>
            </div>
          </div>
        );
      })}
      <p className="text-[11px] leading-relaxed text-stone-400">{deals.comparison_basis}</p>
    </div>
  );
}
