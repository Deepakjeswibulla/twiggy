"use client";

import { useState } from "react";
import { useAuth } from "@/lib/auth";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];

export default function LoginPage() {
  const { login, signup } = useAuth();
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [diet, setDiet] = useState("nonveg");
  const [allergens, setAllergens] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [budget, setBudget] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (mode === "login") {
        await login(email, password);
      } else {
        await signup({
          email,
          password,
          name: name || "Twiggy user",
          diet,
          allergens: allergens
            .split(",")
            .map((value) => value.trim())
            .filter(Boolean),
          city,
          budget: budget ? Number(budget) : null,
        });
      }
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card mx-auto mt-10 max-w-md p-6">
      <div className="mb-4 flex gap-2">
        {(["login", "signup"] as const).map((option) => (
          <button
            key={option}
            className={`flex-1 rounded-xl px-3 py-2 text-sm ${
              mode === option ? "bg-brand-600 text-white" : "bg-stone-100 text-stone-600"
            }`}
            onClick={() => setMode(option)}
          >
            {option === "login" ? "Sign in" : "Create account"}
          </button>
        ))}
      </div>

      <form className="space-y-3" onSubmit={submit}>
        {mode === "signup" && (
          <div>
            <label className="mb-1 block text-sm font-medium">Name</label>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
        )}
        <div>
          <label className="mb-1 block text-sm font-medium">Email</label>
          <input className="input" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-sm font-medium">Password</label>
          <input
            className="input"
            type="password"
            required
            minLength={8}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>

        {mode === "signup" && (
          <>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-sm font-medium">Diet</label>
                <select className="input" value={diet} onChange={(e) => setDiet(e.target.value)}>
                  {["veg", "jain", "eggetarian", "nonveg"].map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-sm font-medium">City</label>
                <select className="input" value={city} onChange={(e) => setCity(e.target.value)}>
                  {CITIES.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <div>
              <label className="mb-1 block text-sm font-medium">Allergens (comma separated)</label>
              <input
                className="input"
                placeholder="peanut, dairy"
                value={allergens}
                onChange={(e) => setAllergens(e.target.value)}
              />
            </div>
            <div>
              <label className="mb-1 block text-sm font-medium">Default budget (₹, optional)</label>
              <input className="input" inputMode="numeric" value={budget} onChange={(e) => setBudget(e.target.value)} />
            </div>
          </>
        )}

        {error && <p className="text-sm text-red-600">{error}</p>}
        <button className="btn-primary w-full" type="submit" disabled={busy}>
          {busy ? "Please wait…" : mode === "login" ? "Sign in" : "Create account"}
        </button>
      </form>
    </div>
  );
}
