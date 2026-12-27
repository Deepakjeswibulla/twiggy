"use client";

import { Cart, Preview, inr } from "@/lib/api";

export default function CartPanel({
  cart,
  preview,
  onQuantity,
  onRemove,
  onClear,
  onPreview,
  onConfirm,
  busy,
  needsExtra,
  onToggleExtra,
}: {
  cart: Cart | null;
  preview: Preview | null;
  onQuantity: (dishId: string, quantity: number) => void;
  onRemove: (dishId: string) => void;
  onClear: () => void;
  onPreview: () => void;
  onConfirm: () => void;
  busy: boolean;
  needsExtra: boolean;
  onToggleExtra: (value: boolean) => void;
}) {
  if (!cart) {
    return <div className="card p-4 text-sm text-stone-500">Loading your cart…</div>;
  }

  return (
    <div className="space-y-4">
      <div className="card p-4">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-semibold">
            Your cart
            {cart.item_count > 0 && (
              <span className="ml-2 rounded-full bg-brand-50 px-2 py-0.5 text-xs font-medium text-brand-700">
                {cart.item_count} item{cart.item_count === 1 ? "" : "s"}
              </span>
            )}
          </h2>
          {cart.items.length > 0 && (
            <button className="text-xs text-stone-500 hover:text-red-600" onClick={onClear} disabled={busy}>
              Clear
            </button>
          )}
        </div>

        {cart.items.length === 0 ? (
          <p className="text-sm text-stone-500">
            Empty. Ask Genie for something — it checks your diet and allergies before anything is added.
          </p>
        ) : (
          <>
            <div
              data-testid="cart-groups"
              className="max-h-72 space-y-3 overflow-y-auto pr-1"
            >
              {(cart.groups && cart.groups.length > 0
                ? cart.groups
                : cart.restaurant
                  ? [
                      {
                        restaurant: {
                          id: cart.restaurant.id || "",
                          name: cart.restaurant.name,
                          cuisine: cart.restaurant.cuisine || "",
                          rating: cart.restaurant.rating || 0,
                          is_open: true,
                          city: "",
                        },
                        items: cart.items,
                        item_count: cart.item_count,
                        subtotal: cart.subtotal,
                        eta_minutes: cart.eta_minutes,
                        distance_km: cart.distance_km,
                      },
                    ]
                  : []
              ).map((group) => (
                <div key={group.restaurant.id} data-testid="cart-group">
                  <div className="mb-2 rounded-xl bg-stone-50 px-3 py-2 text-xs text-stone-600">
                    <span className="font-medium text-stone-800">{group.restaurant.name}</span>
                    {group.restaurant.cuisine ? ` · ${group.restaurant.cuisine}` : ""}
                    {group.restaurant.rating ? ` · ★ ${group.restaurant.rating}` : ""}
                    <div className="text-stone-400">
                      {group.distance_km} km · ETA about {group.eta_minutes} min · subtotal{" "}
                      {inr(group.subtotal)}
                    </div>
                  </div>
                  <ul data-testid="cart-items" className="space-y-3">
                    {group.items.map((item) => (
                      <li key={item.dish_id} className="flex items-start gap-2">
                        <span className={item.veg_type === "veg" ? "veg-dot mt-1" : "nonveg-dot mt-1"} />
                        <div className="flex-1">
                          <div className="text-sm font-medium leading-tight">{item.name}</div>
                          <div className="text-xs text-stone-500">{inr(item.unit_price)} each</div>
                        </div>
                        <div className="flex items-center gap-1">
                          <button
                            className="h-6 w-6 rounded-lg border border-stone-300 text-sm leading-none"
                            onClick={() => onQuantity(item.dish_id, item.quantity - 1)}
                            disabled={busy}
                            aria-label="Decrease quantity"
                          >
                            −
                          </button>
                          <span className="w-5 text-center text-sm">{item.quantity}</span>
                          <button
                            className="h-6 w-6 rounded-lg border border-stone-300 text-sm leading-none"
                            onClick={() => onQuantity(item.dish_id, item.quantity + 1)}
                            disabled={busy}
                            aria-label="Increase quantity"
                          >
                            +
                          </button>
                        </div>
                        <div className="w-16 text-right text-sm font-medium">{inr(item.line_total)}</div>
                        <button
                          className="text-xs text-stone-400 hover:text-red-600"
                          onClick={() => onRemove(item.dish_id)}
                          disabled={busy}
                          aria-label={`Remove ${item.name}`}
                        >
                          ✕
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
            {(cart.groups?.length || 1) > 1 && (
              <p className="mt-2 text-[11px] text-stone-500">
                {cart.groups?.length} restaurants · separate deliveries with their own arrival times.
              </p>
            )}

            <dl className="mt-4 space-y-1 border-t border-stone-100 pt-3 text-sm">
              <div className="flex justify-between">
                <dt className="text-stone-500">Subtotal</dt>
                <dd>{inr(cart.subtotal)}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-stone-500">Delivery fee</dt>
                <dd>{inr(cart.delivery_fee)}</dd>
              </div>
              <div className="flex justify-between border-t border-stone-100 pt-2 font-semibold">
                <dt>Total</dt>
                <dd>{inr(cart.total)}</dd>
              </div>
            </dl>

            {cart.budget !== null && cart.budget !== undefined && (
              <p className={`mt-2 text-xs ${cart.budget_status === "ok" ? "text-stone-500" : "text-amber-700"}`}>
                Budget {inr(cart.budget)} · {cart.budget_status.replace(/_/g, " ")}
              </p>
            )}
            {cart.warnings.map((warning, i) => (
              <p key={i} className="mt-2 text-[11px] leading-relaxed text-stone-400">
                {warning}
              </p>
            ))}

            {!preview && (
              <button className="btn-primary mt-4 w-full" onClick={onPreview} disabled={busy}>
                Review order
              </button>
            )}
          </>
        )}
      </div>

      {preview && (
        <div className="card border-brand-300 p-4">
          <div className="mb-2 flex items-center justify-between">
            <h3 className="font-semibold">Order preview</h3>
            <span className="chip bg-amber-100 text-amber-800">awaiting your confirmation</span>
          </div>
          <div className="text-sm text-stone-600">{preview.restaurant.name}</div>
          <ul className="mt-2 space-y-1 text-sm">
            {preview.items.map((item) => (
              <li key={item.dish_id} className="flex justify-between">
                <span>
                  {item.quantity} × {item.name}
                </span>
                <span>{inr(item.line_total)}</span>
              </li>
            ))}
          </ul>
          <dl className="mt-3 space-y-1 border-t border-stone-100 pt-2 text-sm">
            <div className="flex justify-between font-semibold">
              <dt>Total</dt>
              <dd>{inr(preview.pricing.total)}</dd>
            </div>
            <div className="flex justify-between text-xs text-stone-500">
              <dt>ETA</dt>
              <dd>about {preview.delivery.eta_minutes} min · {preview.delivery.distance_km} km</dd>
            </div>
            <div className="flex justify-between text-xs text-stone-500">
              <dt>Deliver to</dt>
              <dd className="text-right">{preview.delivery.address}</dd>
            </div>
          </dl>
          <p className="mt-2 text-[11px] text-stone-400">{preview.pricing.note}</p>
          {preview.constraints.budget_note && (
            <p className="mt-2 text-xs text-amber-700">{preview.constraints.budget_note}</p>
          )}
          {preview.needs_extra_confirmation && (
            <label className="mt-3 flex items-start gap-2 rounded-xl bg-amber-50 p-2 text-xs text-amber-900">
              <input type="checkbox" checked={needsExtra} onChange={(e) => onToggleExtra(e.target.checked)} />
              <span>
                This order is {inr(preview.pricing.total)}, above {inr(preview.high_value_threshold)}. I confirm this
                amount.
              </span>
            </label>
          )}
          <button
            className="btn-primary mt-3 w-full"
            onClick={onConfirm}
            disabled={busy || (preview.needs_extra_confirmation && !needsExtra)}
          >
            Confirm and place order
          </button>
          <p className="mt-2 text-[11px] text-stone-400">
            Confirmation {preview.confirmation_id.slice(0, 14)}… expires in {preview.expires_in_seconds}s. Single use.
          </p>
        </div>
      )}
    </div>
  );
}
