"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  API_BASE,
  api,
  Cart,
  ChatEvent,
  ConversationDetail,
  ConversationSummary,
  Deal,
  DealsResult,
  Order,
  Preview,
  getToken,
  inr,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import CartPanel from "@/components/CartPanel";
import DealCards from "@/components/DealCards";
import OrderTimeline from "@/components/OrderTimeline";
import TraceList, { TraceStep } from "@/components/TraceList";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  trace: TraceStep[];
  preview?: Preview;
  previewSuperseded?: boolean;
  deals?: DealsResult;
  order?: Order;
  error?: string;
  streaming?: boolean;
}

const SUGGESTIONS = [
  "Order something spicy under ₹300 that arrives in 30 minutes. I'm vegetarian and allergic to peanuts.",
  "Get me a light Jain lunch",
  "Chicken biryani for two",
  "Find the cheapest good biryani near me",
  "Something nice",
];

let messageCounter = 0;
const nextId = () => `m${++messageCounter}`;

export default function ChatPage() {
  const { user, loading } = useAuth();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [conversationId, setConversationId] = useState<number | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [needsExtra, setNeedsExtra] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cartOpen, setCartOpen] = useState(false);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  const refreshCart = useCallback(async () => {
    try {
      setCart(await api<Cart>("/api/cart"));
    } catch {
      /* not signed in yet */
    }
  }, []);

  const loadConversations = useCallback(async () => {
    if (!user) return;
    try {
      const data = await api<{ conversations: ConversationSummary[] }>("/api/conversations");
      setConversations(data.conversations);
    } catch {
      /* history is best effort */
    }
  }, [user]);

  useEffect(() => {
    if (user) refreshCart();
    if (user) loadConversations();
  }, [user, refreshCart, loadConversations]);

  const newConversation = () => {
    setMessages([]);
    setConversationId(null);
    setPreview(null);
    setNeedsExtra(false);
    setHistoryOpen(false);
  };

  const resumeConversation = async (id: number) => {
    try {
      const detail = await api<ConversationDetail>(`/api/conversations/${id}`);
      setMessages(
        detail.messages.map((m) => ({
          id: `h${m.id}`,
          role: m.role as "user" | "assistant",
          content: m.content,
          trace: (m.trace || []) as TraceStep[],
        })),
      );
      setConversationId(id);
      setPreview(null);
      setHistoryOpen(false);
    } catch (error: any) {
      alert(error.message);
    }
  };

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  const patchLast = (patch: (message: ChatMessage) => ChatMessage) => {
    setMessages((current) => {
      const copy = [...current];
      const last = copy[copy.length - 1];
      if (last && last.role === "assistant") copy[copy.length - 1] = patch(last);
      return copy;
    });
  };

  const applyEvent = (event: ChatEvent) => {
    switch (event.type) {
      case "trace":
        patchLast((message) => {
          const trace = [...message.trace];
          const index = trace.findIndex((step) => step.id === event.id);
          const step: TraceStep = { id: event.id, label: event.label, status: event.status, detail: event.detail };
          if (index >= 0) trace[index] = { ...trace[index], ...step };
          else trace.push(step);
          return { ...message, trace };
        });
        break;
      case "token":
        patchLast((message) => ({ ...message, content: message.content + event.text }));
        break;
      case "cart":
        setCart(event.cart);
        // the cart changed on the server: any preview shown for the old cart is stale
        setPreview(null);
        setNeedsExtra(false);
        setMessages((current) =>
          current.map((message) =>
            message.preview && !message.previewSuperseded ? { ...message, previewSuperseded: true } : message,
          ),
        );
        break;
      case "preview":
        setPreview(event.preview);
        setNeedsExtra(false);
        patchLast((message) => ({ ...message, preview: event.preview, previewSuperseded: false }));
        break;
      case "deals":
        patchLast((message) => ({ ...message, deals: event.deals }));
        break;
      case "order":
        setPreview(null);
        patchLast((message) => ({ ...message, order: event.order }));
        break;
      case "result":
        patchLast((message) => ({ ...message, content: event.reply || message.content, streaming: false }));
        break;
      case "error":
        patchLast((message) => ({ ...message, error: event.message, streaming: false }));
        break;
      case "done":
        if (event.conversation_id) setConversationId(event.conversation_id);
        break;
      default:
        break;
    }
  };

  const send = async (text: string) => {
    const message = text.trim();
    if (!message || streaming) return;
    setInput("");
    setStreaming(true);
    setMessages((current) => [
      ...current,
      { id: nextId(), role: "user", content: message, trace: [] },
      { id: nextId(), role: "assistant", content: "", trace: [], streaming: true },
    ]);

    try {
      const token = getToken();
      const response = await fetch(`${API_BASE}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
        body: JSON.stringify({ message, conversation_id: conversationId }),
      });
      if (!response.ok || !response.body) {
        const detail = await response.text();
        throw new Error(detail || `Request failed (${response.status})`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() ?? "";
        for (const part of parts) {
          const line = part.trim();
          if (!line.startsWith("data:")) continue;
          try {
            applyEvent(JSON.parse(line.slice(5).trim()));
          } catch {
            /* ignore malformed frame */
          }
        }
      }
      patchLast((message) => ({ ...message, streaming: false }));
    } catch (error: any) {
      patchLast((message) => ({ ...message, error: error?.message || "Something went wrong", streaming: false }));
    } finally {
      setStreaming(false);
      refreshCart();
      loadConversations();
    }
  };

  const changeQuantity = async (dishId: string, quantity: number) => {
    setBusy(true);
    try {
      const updated =
        quantity <= 0
          ? await api<Cart>(`/api/cart/items/${dishId}`, { method: "DELETE" })
          : await api<Cart>(`/api/cart/items/${dishId}`, { method: "PATCH", body: JSON.stringify({ quantity }) });
      setCart(updated);
      setPreview(null);
    } catch (error: any) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  };

  const removeItem = async (dishId: string) => {
    setBusy(true);
    try {
      setCart(await api<Cart>(`/api/cart/items/${dishId}`, { method: "DELETE" }));
      setPreview(null);
    } finally {
      setBusy(false);
    }
  };

  const clearCart = async () => {
    setBusy(true);
    try {
      setCart(await api<Cart>("/api/cart", { method: "DELETE" }));
      setPreview(null);
    } finally {
      setBusy(false);
    }
  };

  const makePreview = async () => {
    setBusy(true);
    try {
      const result = await api<Preview>("/api/orders/preview", { method: "POST" });
      setPreview(result);
      setNeedsExtra(false);
      setMessages((current) => [
        ...current,
        { id: nextId(), role: "assistant", content: "Here is the order preview. Confirm to place it.", trace: [], preview: result },
      ]);
    } catch (error: any) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  };

  const confirmOrder = async () => {
    if (!preview) return;
    setBusy(true);
    try {
      const order = await api<Order>("/api/orders", {
        method: "POST",
        body: JSON.stringify({ confirmation_id: preview.confirmation_id, extra_confirmation: needsExtra }),
      });
      setPreview(null);
      setNeedsExtra(false);
      setMessages((current) => [
        ...current,
        { id: nextId(), role: "assistant", content: `Order #${order.order_id} is placed.`, trace: [], order },
      ]);
      refreshCart();
    } catch (error: any) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  };

  const replaceWithDeal = async (deal: Deal) => {
    setBusy(true);
    try {
      await api("/api/cart", { method: "DELETE" });
      const updated = await api<Cart>("/api/cart/items", {
        method: "POST",
        body: JSON.stringify({ dish_id: deal.dish.dish_id, quantity: deal.quantity_in_cart || 1 }),
      });
      setCart(updated);
      setPreview(null);
      setMessages((current) => [
        ...current,
        {
          id: nextId(),
          role: "assistant",
          content: `Switched your cart to ${deal.dish.name} at ${deal.restaurant.name} (${inr(deal.dish.price)}). Review and confirm the new order.`,
          trace: [],
        },
      ]);
    } catch (error: any) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  };

  if (!user && !loading) {
    return (
      <div className="card mx-auto mt-16 max-w-md p-8 text-center">
        <h1 className="text-xl font-semibold">Sign in to talk to Genie</h1>
        <p className="mt-2 text-sm text-stone-600">
          Genie keeps your diet, allergies, cart and orders private to your account.
        </p>
        <Link href="/login" className="btn-primary mt-6">
          Sign in or create an account
        </Link>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 lg:grid lg:min-h-0 lg:grid-cols-[minmax(0,1fr)_340px] lg:grid-rows-[minmax(0,1fr)] xl:grid-cols-[210px_minmax(0,1fr)_340px]">
      <aside
        data-testid="history-panel"
        className={`${
          historyOpen ? "fixed inset-x-0 bottom-0 top-14 z-40 block overflow-y-auto bg-stone-50 p-4" : "hidden"
        } min-h-0 space-y-3 overflow-y-auto xl:static xl:z-auto xl:block xl:bg-transparent xl:p-0`}
      >
        <div className="card p-3">
          <div className="mb-2 flex items-center justify-between">
            <h2 className="text-sm font-semibold">Conversations</h2>
            <button data-testid="new-conversation" className="btn-secondary px-2 py-1 text-xs" onClick={newConversation}>
              New
            </button>
          </div>
          {conversations.length === 0 ? (
            <p className="text-xs text-stone-500">No conversations yet.</p>
          ) : (
            <ul className="space-y-1">
              {conversations.map((conversation) => (
                <li key={conversation.id}>
                  <button
                    data-testid="conversation-item"
                    className={`w-full rounded-lg px-2 py-1.5 text-left text-xs transition hover:bg-brand-50 ${
                      conversation.id === conversationId ? "bg-brand-50 font-medium text-brand-700" : "text-stone-700"
                    }`}
                    onClick={() => resumeConversation(conversation.id)}
                  >
                    <span className="block truncate">{conversation.title || "New chat"}</span>
                    <span className="block truncate text-[10px] text-stone-400">
                      {conversation.message_count} msg · {new Date(conversation.updated_at).toLocaleDateString()}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        <button
          className="btn-secondary w-full text-xs xl:hidden"
          onClick={() => setHistoryOpen(false)}
        >
          Close history
        </button>
      </aside>

      <section
        data-testid="chat-workspace"
        className="card flex min-h-0 flex-1 flex-col overflow-hidden"
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-stone-100 px-4 py-2">
          <button
            data-testid="history-toggle"
            className="btn-secondary px-2 py-1 text-xs xl:hidden"
            onClick={() => setHistoryOpen((open) => !open)}
          >
            History
          </button>
          <button className="btn-secondary px-2 py-1 text-xs" onClick={newConversation}>
            New conversation
          </button>
          <span className="ml-auto truncate text-xs text-stone-400">
            {conversationId ? `Conversation #${conversationId}` : "New conversation"}
          </span>
        </div>
        <div
          data-testid="chat-scroll"
          className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain p-4 sm:p-6"
        >
          {messages.length === 0 && (
            <div className="mx-auto max-w-xl py-10 text-center">
              <div className="mx-auto grid h-14 w-14 place-items-center rounded-2xl bg-brand-50 text-3xl">🧞</div>
              <h1 className="mt-4 text-2xl font-semibold tracking-tight">What would you like to eat?</h1>
              <p className="mt-2 text-sm text-stone-600">
                I check your diet and allergies before suggesting anything, compare better-value options, and only
                place an order after you approve a preview.
              </p>
              <div className="mt-6 grid gap-2">
                {SUGGESTIONS.map((suggestion) => (
                  <button
                    key={suggestion}
                    className="rounded-xl border border-stone-200 bg-white px-4 py-2 text-left text-sm text-stone-700 transition hover:border-brand-300 hover:bg-brand-50"
                    onClick={() => send(suggestion)}
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((message) => (
            <div
              key={message.id}
              className={`animate-fade-up flex ${message.role === "user" ? "justify-end" : "justify-start"}`}
            >
              <div
                className={`max-w-[92%] rounded-2xl px-4 py-3 text-sm sm:max-w-[85%] ${
                  message.role === "user" ? "bg-brand-600 text-white" : "bg-stone-100 text-stone-800"
                }`}
              >
                {message.role === "assistant" && <TraceList steps={message.trace} />}
                <div className="whitespace-pre-wrap leading-relaxed">
                  {message.content}
                  {message.streaming && !message.content && (
                    <span className="inline-flex gap-1 align-middle">
                      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-stone-400" />
                      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-stone-400 [animation-delay:120ms]" />
                      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-stone-400 [animation-delay:240ms]" />
                    </span>
                  )}
                </div>
                {message.error && <p className="mt-2 text-xs text-red-600">{message.error}</p>}
                {message.preview && (
                  <div
                    className={`mt-3 rounded-xl border p-3 text-xs ${
                      message.previewSuperseded
                        ? "border-stone-200 bg-white/60 text-stone-400"
                        : "border-brand-200 bg-white text-stone-700"
                    }`}
                  >
                    <div className="font-medium">
                      Order preview · {message.preview.restaurant.name} · {inr(message.preview.pricing.total)}
                    </div>
                    <div className="mt-1">
                      {message.preview.items.map((item) => `${item.quantity} × ${item.name}`).join(", ")}
                    </div>
                    <div className="mt-1">
                      {message.previewSuperseded
                        ? "Superseded — your cart changed, so this preview can no longer be confirmed."
                        : "Waiting for your confirmation in the checkout panel."}
                    </div>
                  </div>
                )}
                {message.deals && (
                  <DealCards deals={message.deals} onReplace={replaceWithDeal} busy={busy} />
                )}
                {message.order && (
                  <div className="mt-3 rounded-xl bg-white p-3">
                    <OrderTimeline order={message.order} />
                  </div>
                )}
              </div>
            </div>
          ))}
          <div ref={bottomRef} />
        </div>

        <form
          data-testid="chat-composer"
          className="flex shrink-0 items-end gap-2 border-t border-stone-200 bg-white p-3"
          onSubmit={(event) => {
            event.preventDefault();
            send(input);
          }}
        >
          <textarea
            className="input max-h-32 min-h-[44px] flex-1 resize-none"
            placeholder="Tell Genie what you want — e.g. spicy veg under ₹300 in 30 minutes"
            value={input}
            rows={1}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                send(input);
              }
            }}
          />
          <button className="btn-primary h-11" type="submit" disabled={streaming || !input.trim()}>
            {streaming ? "…" : "Send"}
          </button>
        </form>
      </section>

      <aside
        data-testid="cart-panel"
        className="hidden min-h-0 space-y-4 overflow-y-auto lg:block"
      >
        <CartPanel
          cart={cart}
          preview={preview}
          onQuantity={changeQuantity}
          onRemove={removeItem}
          onClear={clearCart}
          onPreview={makePreview}
          onConfirm={confirmOrder}
          busy={busy}
          needsExtra={needsExtra}
          onToggleExtra={setNeedsExtra}
        />
      </aside>

      {/* mobile: the cart is always one tap away */}
      <div className="shrink-0 lg:hidden">
        <button
          type="button"
          data-testid="cart-toggle"
          className="btn-primary w-full"
          onClick={() => setCartOpen((open) => !open)}
        >
          {cartOpen ? "Hide cart" : `Cart · ${cart?.item_count ?? 0} item(s) · ${inr(cart?.total ?? 0)}`}
        </button>
        {cartOpen && (
          <div
            data-testid="cart-drawer"
            className="fixed inset-x-0 bottom-0 top-14 z-40 overflow-y-auto bg-stone-50 p-4 lg:hidden"
          >
            <button type="button" className="btn-secondary mb-3 w-full" onClick={() => setCartOpen(false)}>
              Close
            </button>
            <CartPanel
              cart={cart}
              preview={preview}
              onQuantity={changeQuantity}
              onRemove={removeItem}
              onClear={clearCart}
              onPreview={makePreview}
              onConfirm={confirmOrder}
              busy={busy}
              needsExtra={needsExtra}
              onToggleExtra={setNeedsExtra}
            />
          </div>
        )}
      </div>
    </div>
  );
}
