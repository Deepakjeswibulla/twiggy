"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { api, Cart, Dish, Restaurant, inr } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const CUISINES = ["", "South Indian", "North Indian", "Chinese", "Biryani", "Street Food", "Healthy", "Desserts", "Seafood"];

export default function ExplorePage() {
  const { user, loading } = useAuth();
  const [city, setCity] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [query, setQuery] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [maxEta, setMaxEta] = useState("");
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [openMenu, setOpenMenu] = useState<string | null>(null);
  const [menu, setMenu] = useState<Record<string, Dish[]>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const search = useCallback(async () => {
    if (!user) return;
    const params = new URLSearchParams({ limit: "12" });
    if (city) params.set("city", city);
    if (cuisine) params.set("cuisine", cuisine);
    if (query) params.set("query", query);
    if (maxPrice) params.set("max_price", maxPrice);
    if (maxEta) params.set("max_eta_minutes", maxEta);
    try {
      const data = await api<{ restaurants: Restaurant[] }>(`/api/restaurants?${params.toString()}`);
      setRestaurants(data.restaurants);
    } catch (error: any) {
      setMessage(error.message);
    }
  }, [user, city, cuisine, query, maxPrice, maxEta]);

  useEffect(() => {
    if (user) search();
  }, [user, search]);

  const loadMenu = async (restaurantId: string) => {
    if (openMenu === restaurantId) {
      setOpenMenu(null);
      return;
    }
    setOpenMenu(restaurantId);
    if (!menu[restaurantId]) {
      const data = await api<{ dishes: Dish[] }>(`/api/restaurants/${restaurantId}/menu`);
      setMenu((current) => ({ ...current, [restaurantId]: data.dishes }));
    }
  };

  const addDish = async (dish: Dish) => {
    setBusy(true);
    setMessage(null);
    try {
      const cart = await api<Cart>("/api/cart/items", {
        method: "POST",
        body: JSON.stringify({ dish_id: dish.dish_id, quantity: 1 }),
      });
      setMessage(`Added ${dish.name}. Cart total ${inr(cart.total)}.`);
    } catch (error: any) {
      setMessage(error.message);
    } finally {
      setBusy(false);
    }
  };

  if (!user && !loading) {
    return (
      <div className="card mx-auto mt-16 max-w-md p-8 text-center">
        <h1 className="text-xl font-semibold">Sign in to explore restaurants</h1>
        <Link href="/login" className="btn-primary mt-6">
          Sign in
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="card p-4">
        <h1 className="text-lg font-semibold">Explore restaurants</h1>
        <p className="mt-1 text-sm text-stone-600">
          Every dish shown is already filtered by your diet ({user?.diet}) and allergens (
          {user?.allergens.length ? user.allergens.join(", ") : "none"}).
        </p>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <select className="input" value={city} onChange={(e) => setCity(e.target.value)}>
            <option value="">Your city ({user?.city})</option>
            {CITIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <select className="input" value={cuisine} onChange={(e) => setCuisine(e.target.value)}>
            {CUISINES.map((c) => (
              <option key={c} value={c}>
                {c || "Any cuisine"}
              </option>
            ))}
          </select>
          <input className="input" placeholder="Dish or restaurant" value={query} onChange={(e) => setQuery(e.target.value)} />
          <input className="input" placeholder="Max dish price ₹" value={maxPrice} onChange={(e) => setMaxPrice(e.target.value)} />
          <input className="input" placeholder="Max ETA (min)" value={maxEta} onChange={(e) => setMaxEta(e.target.value)} />
        </div>
        {message && <p className="mt-3 text-sm text-brand-700">{message}</p>}
      </div>

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {restaurants.map((restaurant) => (
          <div key={restaurant.id} className="card flex flex-col p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="font-semibold leading-tight">{restaurant.name}</h2>
                <p className="text-xs text-stone-500">
                  {restaurant.cuisine} · {restaurant.city} · {restaurant.price_band} ₹ band
                </p>
              </div>
              <span className="chip bg-green-100 text-green-700">★ {restaurant.rating}</span>
            </div>
            <p className="mt-2 line-clamp-2 text-xs text-stone-500">{restaurant.description}</p>
            <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-stone-500">
              <span className="chip bg-stone-100">ETA {restaurant.eta_minutes} min</span>
              <span className="chip bg-stone-100">{restaurant.distance_km} km</span>
              <span className="chip bg-stone-100">{restaurant.compatible_dish_count} dishes you can eat</span>
              {!restaurant.is_open && <span className="chip bg-red-100 text-red-700">closed</span>}
            </div>

            {openMenu === restaurant.id ? (
              <div className="mt-3 space-y-2">
                {(menu[restaurant.id] || []).map((dish) => (
                  <div key={dish.dish_id} className="flex items-start gap-2 rounded-xl border border-stone-100 p-2">
                    <span className={dish.veg_type === "veg" ? "veg-dot mt-1" : "nonveg-dot mt-1"} />
                    <div className="flex-1">
                      <div className="text-sm font-medium leading-tight">{dish.name}</div>
                      <div className="text-xs text-stone-500">
                        {inr(dish.price)} · ★ {dish.rating} · {dish.prep_minutes} min prep
                        {dish.jain_friendly ? " · Jain-friendly" : ""}
                      </div>
                      {!dish.compatible && (
                        <div className="text-[11px] text-red-600">Not for you: {dish.compatibility_reasons.join(", ")}</div>
                      )}
                      {dish.allergens.length > 0 && (
                        <div className="text-[11px] text-stone-400">Allergens: {dish.allergens.join(", ")}</div>
                      )}
                    </div>
                    <button
                      className="btn-primary px-3 py-1.5 text-xs"
                      disabled={!dish.compatible || busy}
                      onClick={() => addDish(dish)}
                    >
                      Add
                    </button>
                  </div>
                ))}
              </div>
            ) : (
              <button className="btn-secondary mt-3 w-full" onClick={() => loadMenu(restaurant.id)}>
                View menu
              </button>
            )}
            {openMenu === restaurant.id && (
              <button className="btn-secondary mt-2 w-full" onClick={() => loadMenu(restaurant.id)}>
                Hide menu
              </button>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
