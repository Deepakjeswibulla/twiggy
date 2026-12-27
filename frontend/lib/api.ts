export const API_BASE = process.env.NEXT_PUBLIC_API_URL || "/backend";

export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export interface User {
  id: number;
  email: string;
  name: string;
  diet: Diet;
  allergens: string[];
  city: string;
  address: string;
  lat: number | null;
  lng: number | null;
  budget: number | null;
}

export interface CartItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  veg_type: string;
  spice_level: number;
  allergens: string[];
  prep_minutes: number;
}

export interface Cart {
  cart_id: number;
  version: number;
  cart_hash: string;
  restaurant: { id: string; name: string; cuisine: string; rating: number; is_open: boolean; city: string } | null;
  items: CartItem[];
  item_count: number;
  subtotal: number;
  delivery_fee: number;
  total: number;
  distance_km: number | null;
  eta_minutes: number | null;
  budget: number | null;
  budget_status: string;
  warnings: string[];
  restaurant_count?: number;
  groups?: CartGroup[];
}

export interface Dish {
  dish_id: string;
  name: string;
  restaurant_id: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
  eta_minutes: number;
  compatible: boolean;
  compatibility_reasons: string[];
  allergen_note: string | null;
}

export interface Restaurant {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: number;
  price_band: number;
  is_open: boolean;
  open_hours: string;
  description: string;
  distance_km: number;
  travel_minutes: number;
  eta_minutes: number;
  compatible_dish_count: number;
  matching_dishes?: Dish[];
}

export interface Preview {
  confirmation_id: string;
  expires_at: string;
  expires_in_seconds: number;
  restaurant: { id: string | null; name: string; cuisine: string | null; rating: number | null; city: string };
  restaurant_count?: number;
  groups?: { restaurant: { id: string; name: string; cuisine: string }; items: CartItem[]; subtotal: number; eta_minutes: number; item_count: number }[];
  items: CartItem[];
  item_count: number;
  pricing: { subtotal: number; delivery_fee: number; total: number; note: string };
  delivery: { distance_km: number; travel_minutes: number; prep_minutes: number; eta_minutes: number; address: string; city: string };
  constraints: { diet: string; allergens: string[]; budget: number | null; budget_status: string; budget_note: string | null };
  needs_extra_confirmation: boolean;
  high_value_threshold: number;
  warnings: string[];
}

export interface Order {
  order_id: number;
  status: string;
  restaurant: { id: string; name: string; city: string; cuisine: string } | null;
  items: CartItem[];
  subtotal: number;
  delivery_fee: number;
  total: number;
  eta_minutes: number;
  estimated_arrival: string | null;
  minutes_remaining: number | null;
  address: string;
  created_at: string;
  timeline: { status: string; at: string; note: string }[];
  next_status: string | null;
  can_cancel: boolean;
  lifecycle: string[];
}

export interface Deal {
  kind: string;
  kind_label: string;
  dish: Dish;
  restaurant: Restaurant;
  price_difference_per_unit: number;
  price_difference_pct: number;
  saving_for_quantity: number;
  quantity_in_cart: number;
  quantity_note: string;
  requires_restaurant_switch: boolean;
  score: number;
  reasons: string[];
  caveats: string[];
}

export interface DealsResult {
  reference: { dish: Dish; restaurant: Restaurant; quantity_in_cart: number; eta_minutes: number };
  deals: Deal[];
  deal_count: number;
  priority: string;
  comparison_basis: string;
}

export interface ConversationSummary {
  id: number;
  title: string;
  updated_at: string;
  created_at?: string;
  message_count: number;
  last_message: string;
}

export interface ConversationDetail {
  id: number;
  title: string;
  messages: { id: number; role: string; content: string; trace: unknown[]; created_at: string | null }[];
}

export interface CartGroup {
  restaurant: { id: string; name: string; cuisine: string; rating: number; is_open: boolean; city: string };
  items: CartItem[];
  item_count: number;
  subtotal: number;
  eta_minutes: number;
  distance_km: number;
}

export interface TraceEvent {
  type: "trace";
  id: number;
  label: string;
  status: "running" | "done";
  detail?: string | null;
}

export interface ChatEvent {
  type: string;
  [key: string]: any;
}

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem("twiggy_token");
}

export function setToken(token: string | null) {
  if (typeof window === "undefined") return;
  if (token) window.localStorage.setItem("twiggy_token", token);
  else window.localStorage.removeItem("twiggy_token");
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = getToken();
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
    cache: "no-store",
  });
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { message: text };
  }
  if (!res.ok) {
    const message = data?.message || data?.detail || `Request failed (${res.status})`;
    const error = new Error(typeof message === "string" ? message : JSON.stringify(message));
    (error as any).code = data?.error;
    (error as any).status = res.status;
    (error as any).details = data?.details;
    throw error;
  }
  return data as T;
}

export function inr(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `₹${Math.round(value).toLocaleString("en-IN")}`;
}
