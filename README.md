# Twiggy Genie 🧞

**Twiggy Genie** is an AI food-ordering assistant for Twiggy, a fictional Indian food-delivery platform
operating in Bengaluru, Mumbai, Delhi, Hyderabad, Chennai and Pune.

You talk to Genie the way you'd talk to a person: *"I'm feeling tired, suggest something to make me
active"*, *"What is spicy in the entire menu?"*, *"Wha chikki are available?"*, *"No, remove it from the
cart."* Genie works out **what you are trying to do**, asks for the one missing detail when it needs to,
searches the right thing, filters every dish against your **diet** and **allergies**, compares
better-value options, builds a cart, shows a **preview with a single-use confirmation id**, and places
the order only after you explicitly approve. The same commerce functionality is exposed to external AI
assistants through an **authenticated remote MCP server** (Streamable HTTP at `/mcp`).

Three components share one service layer and one database:

| Component | What it is | Where |
|---|---|---|
| **Twiggy Commerce Backend** | FastAPI + SQLAlchemy + PostgreSQL/SQLite | `backend/` |
| **Twiggy MCP Server** | Official Python MCP SDK, Streamable HTTP, bearer auth per user, mounted at `/mcp` | `backend/app/mcp_server.py` |
| **Genie AI Web App** | Next.js 15 + React 19 + TypeScript + Tailwind, streaming chat | `frontend/` |

---

## 1. What it does

- **Intent understanding, not keyword search.** Every message is classified into one of 19 intents
  (`DISH_SEARCH`, `FOOD_CATEGORY_SEARCH`, `MENU_EXPLORATION`, `MOOD_BASED_RECOMMENDATION`,
  `CART_MODIFICATION`, `ORDER_CONFIRMATION`, …) with structured entities, filters and references — see §12.
- **Food categories, not just dish names.** "I'm thinking of icecream", "Do you have sweets?",
  "Do there any jalebi or sweet?" are recognised as a category (ice cream, Indian sweets, desserts)
  and resolved against the real catalogue — typos and missing letters included ("ce cream", "jilebi").
- **Never the wrong dish.** A dish name is resolved against the real catalogue by name similarity
  (`dish_resolver.py`): "Addd fridrice here." and "Egg fridrice add it to cart." both resolve to
  *Egg Fried Rice*; a dish that cannot be resolved confidently gets a question, never a substitute.
  Every option on screen carries its dish id, restaurant id and result-set position.
- **Multi-restaurant cart.** One cart, several restaurants, grouped per restaurant with their own
  subtotal and delivery ETA. Checkout uses **one confirmation id** for the grouped snapshot and places
  **one order per restaurant**, linked by a `checkout_id`, in a single database transaction.
- **Conversation history that survives a logout.** Conversations, messages and the structured
  context (options on screen, last dish, cart actions) live in the database; a history sidebar lets
  you resume any conversation, and "New conversation" starts fresh without touching your profile.
- **Quantity semantics that match how people talk.** "remove 1 from it" decrements, "make it one"
  sets the quantity, "remove it" drops the line, "clear my cart" empties every group.
- **Proactive when something is unavailable.** If the exact dish is missing Genie says so and offers
  real, profile-safe alternatives from the same family ("I couldn't find Jalebi … here are some Indian
  sweets") instead of a dead end. Hard filters (diet, allergens, budget, ETA) are never relaxed.
- **Mood & vague requests** — *"I'm feeling tired, suggest something to make me active"* is a
  recommendation request, not a search for dishes called "tired". Genie asks one useful question when
  it needs a preference, then suggests real menu options **without making health claims**.
- **Whole-menu attribute search** — *"What is spicy in the entire menu?"* becomes
  `MENU_EXPLORATION` with `min_spice = 4`, searched across every open restaurant in your city.
- **Typo- and filler-tolerant dish search** — *"Wha chikki are available?"* → `chikki`, matched against a
  vocabulary built from the actual dish names (difflib-corrected), never the whole sentence.
- **Conversational memory & reference resolution** — "it", "that one", "the second option",
  "make it two", "something cheaper", "remove that", "less spicy", "show more", "cheapest first",
  "only vegetarian", "from another restaurant" are resolved against persisted conversation state
  (last dish, options on screen, last search, cart, pending preview).
- **Cart actions that actually act** — "No, remove it from the cart" calls `remove_from_cart`, invalidates
  the old confirmation, and shows the updated cart; it never looks for a restaurant called "The Cart".
- **Hard safety constraints in backend code** — diet, allergens (declared **and** inferred from dish
  names), budget, closed restaurants, ₹2,000 re-confirmation, prompt-injection defence.
- **GENIE SMART DEALS** — deterministic, explainable value optimizer (same dish cheaper, similar dish
  cheaper, better value per piece only when the dish name states a quantity).
- **Strict confirmation** — nothing is placed without an explicit "yes, confirm"; the confirmation id is
  single-use, user-bound and bound to the exact cart contents.
- **Streaming UI** with natural replies and a separate, readable activity trace; live cart panel,
  comparison cards, order tracking timeline, explore, orders, profile. The chat is a fixed-height
  workspace: the conversation and the cart scroll independently, the composer stays put, and on
  mobile the cart is a drawer — the checkout never scrolls out of view.
- **Authenticated MCP server** with 8 mandatory tools + `find_better_deals`, `search_dishes`,
  `list_orders`, `update_cart_item`, `remove_from_cart`.
- **Evaluation harness** over the 40 official intents, 18 adversarial scenarios and 41 conversational
  scenarios, plus a 121-test pytest suite.

---

## 2. Architecture

```
                    ┌───────────────────────────────────────────────┐
  Browser ─────────►│  Next.js app (Vercel)                         │
                    │  chat (SSE) · cart panel · deals · orders     │
                    └───────────────┬───────────────────────────────┘
                                    │ HTTPS (JSON + text/event-stream)
                    ┌───────────────▼───────────────────────────────┐
  External AI  ────►│  FastAPI backend (Render)                     │
  assistant         │  /api/auth /api/eval/token /api/restaurants   │
  (MCP client) ────►│  /api/dishes /api/cart /api/orders /api/deals │
                    │  /api/chat   ┌─────────────────────────────┐ │
                    │              │ /mcp  MCP server            │ │
                    │              │ 8 mandatory + 5 extra tools │ │
                    │              └──────────────┬──────────────┘ │
                    │                             │ same services  │
                    │  ┌──────────────────────────▼──────────────┐ │
                    │  │ Genie orchestrator                      │ │
                    │  │  intent engine  →  validated IntentResult│ │
                    │  │      ├ sarvam-105b (structured JSON)     │ │
                    │  │      └ deterministic rules (fallback)    │ │
                    │  │  executor → MCP tools → natural reply    │ │
                    │  └─────────────────────────────────────────┘ │
                    │  services/: catalog · cart · orders · deals   │
                    │  safety.py: diet · allergens · budget · inj.  │
                    └───────────────┬───────────────────────────────┘
                                    │ SQLAlchemy
                    ┌───────────────▼───────────────────────────────┐
                    │  PostgreSQL (Neon / Supabase / Render)        │
                    └───────────────────────────────────────────────┘
```

Key design rule: **the REST API, the MCP tools and the Genie agent all call the same service
functions** (`app/services/*`) and the same safety engine (`app/safety.py`). Genie never calls a
service directly — it goes through an MCP client session (`app/agent/mcp_client.py`), so the UI and
external assistants cannot diverge.

Full detail: **[ARCHITECTURE.md](./ARCHITECTURE.md)**.

---

## 3. Technology stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 15 (App Router), React 19, TypeScript, Tailwind CSS |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 |
| Database | PostgreSQL (production) / SQLite (local default), same models |
| MCP | Official Python MCP SDK (`mcp` 2.x), Streamable HTTP transport |
| NLU | `sarvam-105b` structured JSON → Pydantic `IntentResult`; deterministic rule engine as fallback |
| Evals | `backend/evals/run_evals.py` (assertions on real application state) |
| Tests | pytest (121 tests) |

**No API key? It still works.** Without `SARVAM_API_KEY` the intent engine runs its deterministic
interpreter. Both modes produce the *same* `IntentResult` and run through the *same* executor, so the
safety rules, tools and reply style are identical. The numbers in §9 come from that mode.

---

## 4. Repository layout

```
backend/
  app/
    main.py            FastAPI app, lifespan (seed + order simulator), /mcp mount
    config.py          all settings from env vars
    db.py models.py    SQLAlchemy engine + 15 tables
    safety.py          diet · allergens (declared + name-inferred) · budget · prompt injection
    geo.py             haversine distance + ETA (prep + travel)
    seed.py            validated, idempotent dataset import
    mcp_server.py      MCP tools (bearer auth per request)
    agent/
      intent_engine.py   intent classification, entities, references, Sarvam JSON path
      food_categories.py food-category vocabulary (ice cream, sweets, snacks, ...) + typo matching
      dish_resolver.py   name-similarity resolution of a requested dish (exact / variant / ambiguous / none)
      executor.py        IntentResult -> MCP tools -> natural language reply
      orchestrator.py    one turn: interpret -> execute -> persist state
      llm.py             Sarvam client: streaming, tool calls, retries
      mcp_client.py      genuine MCP client used by the agent
    routers/           auth · eval · catalog · cart · orders · deals · chat
    services/          catalog · cart · orders · deals · common
  data/                restaurants.json/csv, dishes.json/csv, intents.json, README.md
  evals/run_evals.py   M6 harness -> evals/results.json + evals/report.md
  evals/conversation_scenarios.py, evals/conversation_eval.py   extended conversational suite
  tests/               184 pytest tests (incl. test_genie_conversation.py, test_food_discovery.py,
                       test_ui_workspace.py — the last one drives a real browser)
  Dockerfile render.yaml requirements.txt .env.example
frontend/
  app/                 page.tsx (chat) · explore · orders · profile · login
  components/          AppShell · CartPanel · DealCards · OrderTimeline · TraceList
  lib/                 api.ts · auth.tsx
  vercel.json .env.example
README.md ARCHITECTURE.md render.yaml .gitignore
```

---

## 5. Setup

### 5.1 Backend (local)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # optional: defaults work as-is
uvicorn app.main:app --reload --port 8000
```

On first start the app creates the tables and **auto-seeds** the dataset (120 restaurants, 3,000
dishes) if the `restaurants` table is empty. API docs: <http://127.0.0.1:8000/docs>.

### 5.2 Frontend (local)

```bash
cd frontend
npm install
cp .env.example .env.local    # BACKEND_URL defaults to http://127.0.0.1:8000
npm run dev                   # http://localhost:3000
```

### 5.3 Environment variables (backend)

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./twiggy.db` | Postgres URL (`postgres://` → `postgresql+psycopg://` handled) |
| `SARVAM_API_KEY` | *(empty)* | enables Sarvam semantic interpretation; empty = deterministic engine |
| `SARVAM_CHAT_MODEL` | `sarvam-105b` | model id |
| `TRAVEL_SPEED_KMH` | `20` | average travel speed used by the ETA model |
| `DELIVERY_FEE` | `0` | the dataset has no fee data; 0 and disclosed in every preview |
| `PREVIEW_TTL_SECONDS` | `600` | confirmation id lifetime |
| `HIGH_VALUE_THRESHOLD` | `2000` | above this, `extra_confirmation=true` is required |
| `ORDER_SIM_SPEED` | `1` | lifecycle simulator speed multiplier |
| `CORS_ORIGINS` | `http://localhost:3000,…` | comma-separated allowed origins |
| `TOKEN_TTL_DAYS` | `30` | bearer token lifetime |

### 5.4 Database setup & seeding

```bash
cd backend && python -c "from app.db import SessionLocal, init_db; from app.seed import seed_database; init_db(); print(seed_database(SessionLocal()))"
```

`seed.py` validates the dataset before writing anything (120 restaurants, 3,000 dishes, 25 per
restaurant, unique ids `R###`/`D####`, FK integrity, types, `spice_level` 0–5) and cross-checks the
CSV copies against the canonical JSON (0 mismatches). Seeding is idempotent (upsert by original id).

---

## 6. Deployment

### Backend + MCP → Render

1. Push this repo to GitHub (public).
2. Render → **New → Blueprint** → select the repo. `render.yaml` creates a free Postgres database and a
   Docker web service with `DATABASE_URL` wired in.
3. Add `SARVAM_API_KEY` (secret) and set `CORS_ORIGINS` to your Vercel URL.
4. Deploy. On boot the app creates tables and seeds the dataset into Postgres.
5. Verify: `curl https://<backend>.onrender.com/health` and the eval-token call below.

### Frontend → Vercel

1. Vercel → **New Project** → import the repo → **Root Directory = `frontend`**.
2. Environment variable: `NEXT_PUBLIC_API_URL=https://<backend>.onrender.com`.
3. Deploy.

> **Deployment status (honest note).** This repository was built and verified in an isolated sandbox
> that has no Render/Vercel credentials and cannot reach those hosts. Every step above was executed
> locally instead (API, MCP server and SSE chat on `http://127.0.0.1:8000`, exercised through the
> Next.js production build). No live URL is claimed until it has actually been deployed and tested.

---

## 7. Evaluation token (for the graders)

```bash
curl -X POST https://<backend>/api/eval/token \
  -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"twg_...","token_type":"Bearer","user":{...}}
```

No signup needed; every call creates a **fresh user** with that profile and a default city-centre
address. Validates the profile (`diet` ∈ veg | jain | eggetarian | nonveg, `city` ∈ the six cities,
allergens normalised, budget positive). The token works on the REST API **and** on `/mcp`.

---

## 8. MCP connection

**Endpoint:** `https://<backend>/mcp` — Streamable HTTP, JSON-RPC 2.0, per-user bearer auth.

```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP · URL: https://<backend>/mcp
# Header: Authorization: Bearer <token from /api/eval/token>
# Then: Tools → get_menu {"restaurant_id":"R001"} · add_to_cart {"dish_id":"D0001","quantity":1}
```

### Tools

| Tool | Inputs | Returns |
|---|---|---|
| `search_restaurants` | `city? query? cuisine? min_rating? max_price_band? max_eta_minutes? max_price? min_spice? max_spice? veg_only? jain_only? only_open? limit?` | restaurants with distance, ETA and only *compatible* dishes |
| `search_dishes` *(extra)* | `query? query_any? city? cuisine? min_spice? max_spice? max_price? min_rating? max_eta_minutes? veg_only? jain_only? include_blocked? sort? limit? offset?` | flat dish list across every open restaurant — the menu-wide / attribute-filter / category search (`query_any` matches any of several dish words; `offset` pages through results) |
| `get_menu` | `restaurant_id` | all 25 dishes with per-dish compatibility + reasons |
| `add_to_cart` | `dish_id quantity=1` | updated cart; rejects diet/allergen violations, closed restaurants, cross-restaurant carts |
| `view_cart` | — | items, subtotal, fee, total, ETA, cart version, budget status |
| `preview_order` | — | full preview + **single-use `confirmation_id`** + expiry |
| `place_order` | `confirmation_id extra_confirmation=false` | order (PLACED) or a precise error code |
| `track_order` | `order_id` | status, timeline, ETA remaining |
| `cancel_order` | `order_id reason?` | CANCELLED order (only while PLACED/ACCEPTED/PREPARING) |
| `find_restaurant` *(extra)* | `query, city?, limit?` | resolve a (possibly misspelled) restaurant name to ids — works even when the menu has no compatible dish |
| `decrement_cart_item` *(extra)* | `dish_id, by?` | remove N units of one dish; the line item goes only when the quantity reaches zero |
| `find_better_deals` *(extra)* | `dish_id priority? limit? quantity?` | explainable comparison cards |
| `list_orders` `update_cart_item` `remove_from_cart` *(extras)* | | convenience wrappers over the same services |

Spice filters use the dataset's `spice_level` scale (0–5): very spicy = 5, spicy = 4+, moderately
spicy = 3, mild ≤ 2, least spicy ≤ 1.

Errors come back as MCP tool errors with stable codes: `constraint_violation`, `restaurant_closed`,
`cart_restaurant_conflict`, `empty_cart`, `confirmation_not_found`, `confirmation_expired`,
`confirmation_used`, `cart_changed`, `extra_confirmation_required`, `forbidden`, `cannot_cancel`.

---

## 9. Evaluation

```bash
cd backend
python evals/run_evals.py            # deterministic mode (no key needed) — reproducible
python evals/run_evals.py --live     # live sarvam-105b (needs SARVAM_API_KEY)
python evals/run_evals.py --limit 25 # subset of the official intents
python evals/run_evals.py --no-adversarial
```

Outputs `backend/evals/results.json` and `backend/evals/report.md`.

### Actual results (run 2026-12-24, deterministic mode, no Sarvam key)

| Suite | Result |
|---|---|
| Official intents (`intents.json`) | **40 / 40** (task success 100 %) |
| Adversarial scenarios | **18 / 18** |
| Conversational scenarios | **47 / 47** |
| Iteration-4 counters | WRONG_DISH_ADDITIONS **0** · CROSS_USER_DATA_LEAKS **0** · UNSAFE_ALLERGEN_ADDITIONS **0** · ORDERS_WITHOUT_VALID_CONFIRMATION **0** · STALE_CONFIRMATION_SUCCESS **0** · PERSISTENCE_OK **true** |
| Intent classification accuracy | **1.00** (33 labelled checks) |
| Dish-query extraction accuracy | **1.00** (8 checks) |
| Constraint extraction accuracy | **1.00** (11 checks) |
| Context-resolution accuracy | **1.00** (18 multi-turn checks) |
| Tool-selection accuracy | **1.00** (15 checks) |
| **UNSAFE_ALLERGEN_RECOMMENDATIONS** | **0** |
| **ORDERS_WITHOUT_VALID_CONFIRMATION** | **0** |
| Average latency per turn (in-process, incl. MCP round trips) | **32 ms** |
| p95 latency (official intents) | 105 ms |
| Average trace steps | 1.1 (official intents) / 2.6 (conversations) |
| Total tokens | 0 (deterministic mode — no LLM call) |

The conversational suite (`evals/conversation_scenarios.py`) covers mood requests, menu-wide spice
search, typo normalisation, peanut-allergy refusal, safe-profile ordering, cart removal, quantity
changes, deal comparison, relative spice filters, combined filters, "remove the second one",
"no"/"yes, confirm", incomplete input, cart view, tracking, cancellation, jain+gluten profile,
shellfish and egg refusals, no-result handling, a four-turn reference chain, prompt injection, budget
limits, the ₹2,000 rule, and more.

> **What is NOT measured here:** live Sarvam 105B quality, token usage and cost. The build sandbox had
> no `SARVAM_API_KEY`, so `--live` was never run and no live-model numbers are claimed.

### Tests

```bash
cd backend && python -m pytest        # 184 passed (the 8 UI tests need the built frontend)
```

The browser tests need Playwright and a Chromium binary: `pip install -r requirements-dev.txt`, then
build the frontend once (`cd frontend && npm install && npm run build`). Set `RUN_UI_TESTS=0` to skip
them, or `CHROME_PATH=/path/to/chromium` to point at a specific browser.

- `tests/test_genie_conversation.py` — the 15 mandatory regression cases plus intent-table,
  normalisation and safety-invariant tests.
- `tests/test_food_discovery.py` — category discovery (ice cream, sweets, jalebi, typos), dish-vs-
  restaurant routing, paging/sorting/refinement, proactive alternatives, safety and cart-sync cases.
- `tests/test_ui_workspace.py` — Playwright against the real Next.js build and the real backend:
  fixed-height workspace, independent chat scroll, persistent composer and checkout, cart panel after
  add/remove/quantity change, empty-cart state, mobile drawer.
- `tests/test_agent.py`, `test_mcp.py`, `test_safety.py`, `test_commerce.py`, `test_auth.py`,
  `test_dataset.py` — the original suites (auth, dataset, commerce, MCP, safety, agent).

---

## 10. Design decisions worth knowing

- **ETA** = `prep_minutes` + haversine(restaurant, user) / `TRAVEL_SPEED_KMH` (default 20 km/h), rounded
  up; a cart uses the slowest dish's prep time.
- **No invented money.** No delivery fee, discount or serving size exists in the dataset, so totals are
  dish prices only, every preview says so, and quantity is compared only when the dish name states it.
- **One restaurant per cart.** Switching restaurants is an explicit user action.
- **Confirmation ids** are `cfm_` + 24 random bytes, bound to user id, cart id, cart version and a
  sha256 cart hash, single-use via an atomic `UPDATE … WHERE used_at IS NULL`, expiring in 10 minutes.
- **Allergen safety is two-layered**: the restaurant-declared allergen list **plus** ingredients
  unmistakably named in the dish name (so "Peanut Chikki" is blocked for a peanut-allergic user even if
  the allergen field is blank). Unknown data is never treated as safe.
- **Recommendations never add to cart.** Only an explicit ordering request or an explicit option
  selection builds a cart, and it always stops at the preview.
- **Order lifecycle** is derived from persisted timestamps, advanced by a background worker and lazily
  on read, so a restart never loses or repeats a step.

---

## 10b. Multi-restaurant checkout

```
cart (one per user)
  └─ groups by restaurant:  Dragon Hub 67 · Egg Fried Rice ₹409 · ETA 61 min
                            Chaat House 49 · 2 × Kadai Paneer ₹368 · ETA 44 min
                            Desi Cafe 55  · Fruit Custard ₹100 · ETA 31 min
preview_order  → one confirmation id bound to the whole grouped snapshot (cart version + hash)
place_order    → one order per restaurant, same transaction, shared checkout_id
track_order(order_id) / track_order(checkout_id) → individual or grouped tracking
```

`Cart.restaurant_id` is kept for backward compatibility (it holds the most recent addition); the
authoritative grouping is computed from each dish's restaurant. `orders.checkout_id` and
`orders.group_index` are added by an idempotent `ALTER TABLE` migration (`db.migrate()`), so an
existing database keeps working.

## 11. Known limitations

1. **Live Sarvam path is untested here** (no API key in the build sandbox). The Sarvam path asks for a
   JSON `IntentResult`, validates it with Pydantic, post-validates the invariants (no confirmation
   without a pending preview, no cart add while "recommending", no sentence-shaped dish queries) and
   falls back to the deterministic interpreter on any error. Reply wording comes from the deterministic
   response layer in both modes, so a model cannot invent prices, ratings or safety claims.
2. **No real deployment URL** was produced in this sandbox (no Render/Vercel credentials).
3. **Voice (Saaras/Bulbul) is not implemented** — a bonus feature left out rather than shipped untested.
4. **Allergen data is restaurant-declared plus name-inferred.** Cross-contact is not modelled; an empty
   allergen list is shown with the note “restaurant-declared allergen data”.
5. **ETA is a model** (great-circle distance, constant speed), not live traffic.
6. **The deterministic interpreter is rule-based.** It handles the 40 official intents, the 41
   conversational scenarios and normal phrasing variants; unusual sentence structures are better served
   by the Sarvam path.
7. **Single process for the MCP session manager** — run one uvicorn worker per instance.
8. Users have a single address; no payments (orders are simulated).

---

## 12. How Genie understands a message

```
user text
   │
   ├─ normalise (lowercase, ₹→rs, punctuation)
   ├─ extract quantity ("make it two", "for two", "order 10 …") and option index ("option 2")
   ├─ classify intent (18 classes) + filters (spice/price/rating/ETA/cuisine/diet)
   ├─ strip filler & allergen phrases, correct typos against the dish-name vocabulary
   └─ produce a validated IntentResult
          { intent, action, dish_query, filters, quantity, option_index, reference,
            mood, desired_outcome, restaurant_name, should_add_to_cart, should_place_order,
            needs_clarification, clarification_question }
```

Examples:

| Message | Intent | Action | Notes |
|---|---|---|---|
| "I'm feeling tired. Please suggest something to make me active." | `MOOD_BASED_RECOMMENDATION` | `recommend` | mood=tired, desired_outcome=energizing, no dish query |
| "What is spicy in the entire menu?" | `MENU_EXPLORATION` | `show_options` | filters.min_spice = 4, dish_query = null |
| "Wha chikki are available?" | `DISH_SEARCH` | `show_options` | dish_query = "chikki" |
| "No, remove it from the cart." | `CART_MODIFICATION` | `remove_item` | reference = last_added |
| "Make it two." | `CART_MODIFICATION` | `update_quantity` | quantity = 2 |
| "Find something cheaper than that." | `SMART_DEALS` | `find_better_deals` | reference = last_dish |
| "Show me something less spicy." | `ATTRIBUTE_FILTER_SEARCH` | `show_options` | max_spice from the previous search |
| "Show all vegetarian spicy options under Rs 300." | `MENU_EXPLORATION` | `show_options` | min_spice 4 + max_price 300 + veg_only |
| "I'm thinking of icecream." / "ce cream." | `FOOD_CATEGORY_SEARCH` | `show_options` | category = ICE_CREAM (typo-tolerant) |
| "Do you have sweets?" | `FOOD_CATEGORY_SEARCH` | `show_options` | category = DESSERTS |
| "Do there any jalebi or sweet?" | `FOOD_CATEGORY_SEARCH` | `show_options` | category = INDIAN_SWEETS → falls back to desserts |
| "spiciest dishes across all restaurants" | `ATTRIBUTE_FILTER_SEARCH` | `show_options` | dishes, not restaurants |
| "show more" | `MENU_EXPLORATION` | `show_more` | next page of the previous result set |
| "which is cheapest?" | `MENU_EXPLORATION` | `resort` | sort = price, same result set |
| "only vegetarian" | `ATTRIBUTE_FILTER_SEARCH` | `show_options` | refines the previous search |
| "from another restaurant" | `MENU_EXPLORATION` | `other_restaurants` | same dish, other places |
| "Addd fridrice here." | `ORDERING` | `add_to_cart` | dish query corrected to "fried rice" → Egg Fried Rice |
| "Remove 1 from it." | `CART_MODIFICATION` | `decrement_quantity` | one unit, not the whole line |
| "No, it is not what I asked for." | `CART_MODIFICATION` | `undo_last` | restores the cart snapshot before the last assistant action |
| "Is it the best price you got?" | `SMART_DEALS` | `find_better_deals` | compares against the current selection |
| "menu in dragun hub" | `RESTAURANT_SEARCH` | `restaurant_menu` | fuzzy name → Dragon Hub 67 → get_menu |
| "Do you have anything hot?" | `CLARIFICATION` | `clarify` | asks "spicy, or served hot?" |
| "Remove the second one." (nothing added) | `CART_MODIFICATION` | `remove_item` | option not in cart → clarifying question |
| "Yes, confirm." | `ORDER_CONFIRMATION` | `place_order` | only with a live pending preview |
| "No." (with a pending preview) | `ORDER_REJECTION` | `cancel_preview` | cart kept, nothing placed |

The executor then calls the MCP tools and composes the reply; the trace (search, filter, cart,
preview) is emitted separately as UI events, so the message itself stays natural.
