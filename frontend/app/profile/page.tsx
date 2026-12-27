"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, User } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = ["veg", "jain", "eggetarian", "nonveg"];
const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish", "fish"];

export default function ProfilePage() {
  const { user, loading, refresh } = useAuth();
  const [diet, setDiet] = useState("nonveg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [city, setCity] = useState("Bengaluru");
  const [address, setAddress] = useState("");
  const [budget, setBudget] = useState("");
  const [name, setName] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!user) return;
    setDiet(user.diet);
    setAllergens(user.allergens);
    setCity(user.city);
    setAddress(user.address);
    setBudget(user.budget ? String(user.budget) : "");
    setName(user.name);
  }, [user]);

  const save = async () => {
    setSaving(true);
    setMessage(null);
    try {
      await api<User>("/api/me", {
        method: "PATCH",
        body: JSON.stringify({
          name,
          diet,
          allergens,
          city,
          address,
          budget: budget ? Number(budget) : null,
        }),
      });
      await refresh();
      setMessage("Saved. Genie will use these preferences from your next message.");
    } catch (error: any) {
      setMessage(error.message);
    } finally {
      setSaving(false);
    }
  };

  if (!user && !loading) {
    return (
      <div className="card mx-auto mt-16 max-w-md p-8 text-center">
        <h1 className="text-xl font-semibold">Sign in to edit your profile</h1>
        <Link href="/login" className="btn-primary mt-6">
          Sign in
        </Link>
      </div>
    );
  }

  return (
    <div className="card mx-auto max-w-2xl p-6">
      <h1 className="text-lg font-semibold">Your profile</h1>
      <p className="mt-1 text-sm text-stone-600">
        These preferences are enforced by the backend on every search, cart change, preview and order.
      </p>

      <div className="mt-6 space-y-4">
        <div>
          <label className="mb-1 block text-sm font-medium">Name</label>
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} />
        </div>

        <div>
          <label className="mb-1 block text-sm font-medium">Diet</label>
          <div className="flex flex-wrap gap-2">
            {DIETS.map((option) => (
              <button
                key={option}
                className={`rounded-xl border px-3 py-1.5 text-sm capitalize ${
                  diet === option ? "border-brand-500 bg-brand-50 text-brand-700" : "border-stone-300 text-stone-600"
                }`}
                onClick={() => setDiet(option)}
              >
                {option}
              </button>
            ))}
          </div>
        </div>

        <div>
          <label className="mb-1 block text-sm font-medium">Allergens</label>
          <div className="flex flex-wrap gap-2">
            {ALLERGENS.map((option) => {
              const active = allergens.includes(option);
              return (
                <button
                  key={option}
                  className={`rounded-xl border px-3 py-1.5 text-sm ${
                    active ? "border-red-400 bg-red-50 text-red-700" : "border-stone-300 text-stone-600"
                  }`}
                  onClick={() =>
                    setAllergens(active ? allergens.filter((a) => a !== option) : [...allergens, option])
                  }
                >
                  {option.replace("_", " ")}
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-sm font-medium">City</label>
            <select className="input" value={city} onChange={(e) => setCity(e.target.value)}>
              {CITIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-sm font-medium">Default budget (₹)</label>
            <input className="input" inputMode="numeric" value={budget} onChange={(e) => setBudget(e.target.value)} />
          </div>
        </div>

        <div>
          <label className="mb-1 block text-sm font-medium">Delivery address</label>
          <input className="input" value={address} onChange={(e) => setAddress(e.target.value)} />
          <p className="mt-1 text-xs text-stone-500">
            Delivery ETA is calculated from the restaurant to your city location using haversine distance.
          </p>
        </div>

        <button className="btn-primary" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save profile"}
        </button>
        {message && <p className="text-sm text-brand-700">{message}</p>}
      </div>
    </div>
  );
}
