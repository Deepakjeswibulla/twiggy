"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Order, api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import OrderTimeline from "@/components/OrderTimeline";

export default function OrdersPage() {
  const { user, loading } = useAuth();
  const [orders, setOrders] = useState<Order[]>([]);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!user) return;
    try {
      const data = await api<{ orders: Order[] }>("/api/orders");
      setOrders(data.orders);
    } catch (error: any) {
      setMessage(error.message);
    }
  }, [user]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const cancel = async (orderId: number) => {
    try {
      await api(`/api/orders/${orderId}/cancel`, { method: "POST" });
      load();
    } catch (error: any) {
      setMessage(error.message);
    }
  };

  if (!user && !loading) {
    return (
      <div className="card mx-auto mt-16 max-w-md p-8 text-center">
        <h1 className="text-xl font-semibold">Sign in to see your orders</h1>
        <Link href="/login" className="btn-primary mt-6">
          Sign in
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">My orders</h1>
        <button className="btn-secondary" onClick={load}>
          Refresh
        </button>
      </div>
      {message && <p className="text-sm text-red-600">{message}</p>}
      {orders.length === 0 ? (
        <div className="card p-8 text-center text-sm text-stone-500">
          No orders yet. <Link href="/" className="text-brand-600 underline">Ask Genie</Link> for something.
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {orders.map((order) => (
            <div key={order.order_id} className="card p-4">
              <OrderTimeline order={order} />
              {order.can_cancel && (
                <button className="btn-secondary mt-3 w-full" onClick={() => cancel(order.order_id)}>
                  Cancel order
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
