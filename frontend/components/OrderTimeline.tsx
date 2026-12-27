"use client";

import { Order, inr } from "@/lib/api";

const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const LABELS: Record<string, string> = {
  PLACED: "Order placed",
  ACCEPTED: "Restaurant accepted",
  PREPARING: "Preparing",
  OUT_FOR_DELIVERY: "Out for delivery",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

export default function OrderTimeline({ order }: { order: Order }) {
  const currentIndex = STEPS.indexOf(order.status);
  const cancelled = order.status === "CANCELLED";
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <div className="text-sm font-semibold">Order #{order.order_id}</div>
          <div className="text-xs text-stone-500">
            {order.restaurant?.name} · {inr(order.total)}
          </div>
        </div>
        <span
          className={`chip ${
            cancelled ? "bg-red-100 text-red-700" : order.status === "DELIVERED" ? "bg-green-100 text-green-700" : "bg-brand-100 text-brand-700"
          }`}
        >
          {LABELS[order.status] ?? order.status}
        </span>
      </div>

      {!cancelled && (
        <ol className="space-y-2">
          {STEPS.map((step, index) => {
            const done = index <= currentIndex;
            return (
              <li key={step} className="flex items-center gap-3 text-sm">
                <span
                  className={`grid h-5 w-5 place-items-center rounded-full text-[10px] ${
                    done ? "bg-brand-600 text-white" : "border border-stone-300 text-stone-400"
                  }`}
                >
                  {done ? "✓" : index + 1}
                </span>
                <span className={done ? "text-stone-800" : "text-stone-400"}>{LABELS[step]}</span>
              </li>
            );
          })}
        </ol>
      )}

      <div className="text-xs text-stone-500">
        {order.minutes_remaining !== null && order.minutes_remaining !== undefined && order.status !== "DELIVERED"
          ? `About ${order.minutes_remaining} min to arrival`
          : order.status === "DELIVERED"
            ? "Delivered"
            : cancelled
              ? "This order was cancelled"
              : ""}
      </div>

      <ul className="space-y-1 border-t border-stone-100 pt-2 text-xs text-stone-500">
        {order.items.map((item) => (
          <li key={item.dish_id}>
            {item.quantity} × {item.name} — {inr(item.line_total)}
          </li>
        ))}
      </ul>
    </div>
  );
}
