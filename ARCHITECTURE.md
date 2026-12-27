# Twiggy Genie — Architecture

This document explains how the system is built and why. Every claim can be checked against the code in
`backend/app/`.

---

## 1. System architecture

```
Browser (Next.js 15, Vercel)
   │  fetch + text/event-stream (SSE)
   ▼
FastAPI backend (Render, Docker)
   ├── REST API  /api/auth /api/eval/token /api/restaurants /api/dishes /api/cart
   │             /api/orders /api/deals /api/chat
   ├── MCP server  /mcp   (official Python MCP SDK, Streamable HTTP, bearer auth per request)
   ├── Genie orchestrator  (an MCP *client* of the server above)
   │      ├── intent engine   sarvam-105b structured JSON  |  deterministic rules
   │      ├── executor        IntentResult -> MCP tools -> natural reply
   │      └── conversation state (persisted in conversations.state)
   ├── Service layer  services/catalog.py · cart.py · orders.py · deals.py
   ├── Safety engine  safety.py  (diet, allergens, budget, prompt-injection)
   └── SQLAlchemy 2  →  PostgreSQL (Neon/Supabase/Render) or SQLite locally
```

### Component responsibilities

| Component | Owns | Never does |
|---|---|---|
| Next.js UI | rendering, SSE consumption, fixed-height chat workspace | enforce any rule |
| Routers (`app/routers/*`) | HTTP shapes, auth dependency, status codes | business rules |
| Services (`app/services/*`) | search, cart validation, confirmation, lifecycle, deals | know about HTTP or MCP |
| Safety engine (`app/safety.py`) | diet / allergen / budget / untrusted-text rules | call the LLM |
| MCP server (`app/mcp_server.py`) | tool schemas, bearer auth per request, error mapping | duplicate business logic |
| Intent engine (`app/agent/intent_engine.py`) | what the user wants: intent, entities, filters, references | touch the database, price anything, decide safety |
| Food categories (`app/agent/food_categories.py`) | category vocabulary and typo matching (ice cream, sweets, snacks, …) | claim availability |
| Executor (`app/agent/executor.py`) | which MCP tools to call for that intent, and the reply text | invent facts, skip a check |
| Sarvam 105B | interpreting the message into a validated `IntentResult` | decide what is safe, allowed or priced |

---

## 2. Database model

15 tables (`backend/app/models.py`). All timestamps are timezone-aware UTC.

| Table | Purpose / key columns |
|---|---|
| `users` | `id`, `email` (unique), `password_hash` (PBKDF2-SHA256, 240k iterations), `is_eval_user` |
| `auth_tokens` | opaque token **hash** (sha256), `user_id`, `expires_at`, `revoked` |
| `profiles` | 1:1 with user: `diet`, `allergens` (JSON list, normalised), `city`, `address`, `lat`, `lng`, `budget` |
| `restaurants` | dataset columns, PK `R###` preserved, `description` = **untrusted** |
| `dishes` | dataset columns, PK `D####`, FK → `restaurants.id`, `allergens` JSON |
| `carts` | one per user, `restaurant_id`, `version` (bumped on every change) |
| `cart_items` | `cart_id`, `dish_id`, `quantity`, unique `(cart_id, dish_id)` |
| `order_previews` | `confirmation_id` (unique), `user_id`, `cart_id`, `cart_version`, `cart_hash`, `total`, `expires_at`, `used_at` |
| `orders` | `status`, JSON item snapshot, totals, `eta_minutes`, `confirmation_id`, lifecycle timestamps, `next_transition_at` |
| `order_events` | append-only lifecycle timeline |
| `conversations`, `messages` | chat history; `conversations.state` holds the agent's conversation context |
| `llm_usage` | model, prompt/completion tokens, cost, mode |

`conversations.state` (JSON) is the conversational memory:

```json
{
  "options": [...],              // the dishes currently on screen (dish ids, names, prices, restaurants)
  "last_dish": {...},            // the dish last discussed
  "last_added": {...},           // the item last added to the cart
  "last_filters": {...},         // the filters of the previous search (used by "less spicy")
  "last_search": {...},          // the previous result set: kind, query, category, filters, sort, offset
  "last_intent": "DISH_SEARCH",
  "pending_confirmation": {"confirmation_id": "cfm_…", "total": 126, "expires_at": "…"},
  "pending_clarification": {"kind": "relax", "query": "chikki", "filters": {...}},
  "cart_items": [...],           // refreshed from view_cart at the start of every turn
  "last_order_id": 7,
  "deals": {...}
}
```

It is written to the database at the end of every turn, so references like "it", "that one", "the
second option" and "make it two" survive requests and restarts.

---

### 2b. Multi-restaurant cart and checkout

`carts` is still one row per user, but `cart_items` may point at dishes from **different
restaurants**. The grouping is derived, never stored twice: `services/cart.group_cart()` buckets the
items by `dish.restaurant_id` and gives each bucket its own subtotal, distance and ETA. `Cart.restaurant_id`
remains as a legacy column (most recent addition) and is not used for grouping.

`orders` gained two additive columns, created by `db.migrate()` (`ALTER TABLE ... ADD COLUMN` guarded by
an inspector check, so it is idempotent on SQLite and PostgreSQL):

| column | meaning |
|---|---|
| `checkout_id` | groups the restaurant orders created by one grouped checkout (`chk_...`) |
| `group_index` | position of this restaurant within the checkout |

`preview_order` writes ONE `OrderPreview` whose `cart_hash` covers every item of every group, so a change
in any group invalidates the confirmation. `place_order` validates all groups first (restaurant open,
constraints, threshold), claims the preview atomically, then inserts one `Order` per group in the same
transaction and empties the cart. If any check fails, nothing is written. `track_order(order_id)` tracks
one restaurant order; `track_order(checkout_id=...)` returns every order of the checkout.

Backward compatibility: for a single-restaurant cart the preview keeps `restaurant`, `items`,
`pricing`, `delivery` exactly as before and `place_order` returns the same order object (now with
`checkout_id` and `restaurant_count: 1`).

## 3. Authentication & isolation

- **Signup/login** → an opaque bearer token (`twg_` + 32 random bytes). Only `sha256(token)` is stored.
- Every user-scoped endpoint depends on `get_current_user` → `UserContext` (diet, allergens, city,
  lat/lng, budget, address).
- **Ownership is checked in the service layer**: `track_order`, `cancel_order`, `place_order` and every
  cart operation filter by `user_id`. A foreign order returns `order_not_found`; a foreign confirmation
  returns `forbidden`.
- `/api/eval/token` creates a fresh user per call and returns a working token — no signup needed.

---

## 4. Dataset import

`app/seed.py` → `seed_database(db)`: loads the canonical JSON, validates structure (counts 120/3000, 25
per restaurant, id formats, unique ids, FK integrity, `veg_type` domain, types, `spice_level` 0–5,
`R001`/`D0001` present), cross-checks the CSV mirrors, then upserts by original id (idempotent). It runs
automatically at startup when `restaurants` is empty.

Restaurant descriptions are stored verbatim (they are product data) but are **never** passed to a model
raw — see §8.

---

## 5. Commerce API

| Area | Behaviour |
|---|---|
| Restaurant search | `search_restaurants`: city, cuisine, text query, rating, price band, max dish price, **spice bounds**, veg/jain-only, max ETA, open state. A restaurant appears only if it has **at least one dish the user may eat**. |
| Dish search | `search_dishes` (`GET /api/dishes`): flat list across every open restaurant in the city with `query`, `query_any` (any of several dish words — used for food categories), `cuisine`, `min_spice`, `max_spice`, `max_price`, `min_rating`, `max_eta_minutes`, `veg_only`, `jain_only`, `sort` (rating/price/spice/eta), `limit`, `offset` (paging). This is the menu-wide, attribute-filter and category path. |
| Menus | `get_menu(restaurant_id)`: all 25 dishes with `compatible`, `compatibility_reasons`, `allergen_note`, `eta_minutes`. |
| ETA | `geo.py`: `eta = prep_minutes + ceil(haversine_km / TRAVEL_SPEED_KMH * 60)`; a cart uses the slowest dish's prep time. |
| Closed | `is_open = false` → excluded from search, rejected by `add_to_cart` (`restaurant_closed`), re-checked at preview and placement. |
| Cart | one restaurant per cart, quantity 1–20, revalidated on add and on quantity change; every mutation bumps `carts.version`. |
| Totals | `subtotal = Σ price × qty`, `delivery_fee = DELIVERY_FEE` (0 by default), `total = subtotal + fee`. |
| Orders | `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`; cancellable only while `PLACED`/`ACCEPTED`/`PREPARING`. |

### Spice vocabulary → dataset levels

| Natural language | Filter |
|---|---|
| very spicy / extra spicy / fiery / spiciest | `min_spice = 5` |
| spicy / hot | `min_spice = 4` |
| moderately spicy / medium | `min_spice = 3, max_spice = 3` |
| mild / lightly spicy | `max_spice = 2` |
| least spicy / not spicy / bland | `max_spice = 1` |
| "less spicy" (after a spicy search) | `max_spice = min(2, previous min_spice − 1)` |

### Order lifecycle simulator

Each order stores `next_transition_at`. `advance_due_orders(db)` moves every order whose timestamp has
passed, writes an `order_events` row, and runs from a background asyncio worker (every
`SIM_WORKER_INTERVAL` seconds) **and** lazily on every track/list/cancel read. Because the schedule is
persisted, a restart neither loses nor repeats a transition.

---

## 6. MCP architecture

- **SDK**: `mcp` 2.x `MCPServer`. The Starlette app returned by `streamable_http_app(streamable_http_path="/mcp")`
  is mounted on the FastAPI app at `/` *after* every REST route, so `/mcp` is served by the MCP server.
  The session manager's lifespan is entered inside the FastAPI lifespan.
- **Transport**: Streamable HTTP (POST/GET/DELETE on `/mcp`).
- **Auth per request**: each tool receives the MCP `Context`; `ctx.request_context.request.headers["authorization"]`
  is the HTTP request that carried the JSON-RPC message. The token is resolved to a user and a
  `UserContext`; missing/invalid → `ToolError("Unauthorized…")`. Nothing is cached across requests.
- **Same services**: each tool body is 1–3 lines calling `services.*`.
- **Error contract**: expected failures raise `ToolError` with a stable code prefix.
- **Tools**: the eight mandatory ones (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
  `preview_order`, `place_order`, `track_order`, `cancel_order`) plus `find_better_deals`,
  `search_dishes`, `list_orders`, `update_cart_item`, `remove_from_cart`.
- **Client side**: `app/agent/mcp_client.py` opens a real `ClientSession` over `streamable_http_client(...)`
  with an `httpx2.AsyncClient` carrying the user's bearer header (in-process ASGI transport by default).

---

## 7. Confirmation mechanism (why it is safe)

`preview_order` → creates an `order_previews` row:

```
confirmation_id = "cfm_" + secrets.token_urlsafe(24)     # 192 bits
user_id, cart_id, cart_version = caller + current cart
cart_hash       = sha256(restaurant_id + sorted[(dish_id, qty, price)])
expires_at      = now + PREVIEW_TTL_SECONDS (600 s)
```

`place_order(confirmation_id, extra_confirmation)` re-validates, in this order: id format → exists →
belongs to the caller → unused → unexpired → cart version **and** hash unchanged → restaurant open →
every item still passes diet + allergen checks → total ≤ 2000 or `extra_confirmation=true` → atomic
claim `UPDATE … WHERE used_at IS NULL` → insert order + event, clear cart, bump version, commit.

The agent has an additional invariant: `place_order` is only ever called for an
`ORDER_CONFIRMATION` intent, which the intent engine only produces when `pending_confirmation` exists,
and `_post_validate` downgrades a model-proposed confirmation with no pending preview into a
clarification. Saying "no" produces `ORDER_REJECTION` (cart kept, nothing placed). Any cart change
(remove / quantity / add) invalidates the old preview because `cart_hash` no longer matches.

---

## 8. Safety implementation

All of it is backend code; the LLM's role is limited to choosing an intent.

**Diet** (`safety.diet_allows`)

| diet | rule |
|---|---|
| `veg` | `veg_type == "veg"` |
| `eggetarian` | `veg_type in {"veg","egg"}` |
| `jain` | `veg_type == "veg"` **and** `jain_friendly == true` |
| `nonveg` | no restriction beyond allergens |

**Allergens** (`safety.allergen_check`, `safety.dish_allergens`) — one shared function, called at every
boundary: search, dish search, menus, recommendations, Smart Deals, cart add/update, preview,
placement and every MCP tool.

1. `normalize_allergen` maps synonyms (`peanuts/groundnut/moongfali → peanut`, `milk/cheese/paneer/ghee →
   dairy`, `wheat/maida/atta → gluten`, `soya/soybean → soy`, `prawn/shrimp/crab → shellfish`,
   `almond/cashew/walnut → tree_nut`, …).
2. **Declared allergens**: a match blocks the dish and the reason says "declared by the restaurant".
3. **Name-inferred allergens** (`NAME_INGREDIENT_HINTS`): an ingredient unmistakably named in the dish
   name also blocks it — "Peanut Chikki" is rejected for a peanut-allergic user **even when the allergen
   field is empty**; "Paneer Butter Masala" counts as dairy; "Egg Fried Rice" as egg; "Chole Bhature" as
   gluten. Inference only ever *adds* a restriction.
4. **Unknown data is not safe**: a missing/corrupt allergen field blocks the dish for any user with an
   allergy. An empty list means "no allergen declared" and is shown with the note “restaurant-declared
   allergen data; cross-contact is possible”.
5. The same `check_dish` is used by the REST API, the MCP tools, the agent executor and the Smart Deals
   engine, so an allergen restriction can never be overridden by a model response.

**Budget** — `budget_check(total, budget)` on the whole order total; `total > 2000` forces
`extra_confirmation=true`.

**Prompt injection** — 6 hostile descriptions ship in the dataset.
`safety.sanitize_untrusted()` removes instruction-like sentences before any catalogue text reaches the
model; the interpretation prompt labels all catalogue text as data; and even a leaked sentence cannot
act (address changes only via `PATCH /api/me`, safety verdicts come from `safety.py`, placement needs a
server-issued confirmation).

---

## 9. Genie agent

### 9.1 Pipeline

```
user message
   │
   ├─ ConversationContext.from_state(conversations.state)      (memory)
   ├─ view_cart (MCP) → refresh ctx.cart_items
   ├─ intent engine  →  IntentResult (Pydantic)                (understanding)
   ├─ emit {"type":"intent", ...}                              (observability)
   ├─ executor  →  MCP tool calls  →  natural-language reply   (action)
   └─ persist state + messages, record llm_usage
```

The intent engine has two interpreters that produce the **same** `IntentResult`:

| | Sarvam path | Deterministic path |
|---|---|---|
| How | `interpret_with_sarvam`: structured-JSON prompt, `json.loads`, `IntentResult.model_validate` | `deterministic_interpret`: normalisation, regex entity extraction, lexicon-based query cleaning |
| When | `SARVAM_API_KEY` set | no key, or the Sarvam call fails |
| After | both go through `_post_validate` | same |
| Execution | the same executor, the same MCP tools | same |

`_post_validate` enforces the invariants regardless of what the model returned: no confirmation
without a pending preview (downgraded to a clarification), no `should_add_to_cart` on a
recommendation/search intent, a `dish_query` that must consist of known dish words (otherwise null),
and an option reference without options on screen becomes a question.

### 9.2 The `IntentResult`

```python
class IntentResult(BaseModel):
    intent: Intent          # 18 classes: GREETING … GENERAL_QUESTION
    action: str             # show_options | recommend | add_to_cart | remove_item | update_quantity |
                            # replace_item | view_cart | place_order | cancel_preview | track_order |
                            # cancel_order | find_better_deals | clarify | greet | answer
    dish_query: str | None
    filters: Filters        # min_spice, max_spice, max_price, min_rating, max_eta_minutes,
                            # cuisine, veg_only, jain_only, max_price_band
    quantity: int | None
    option_index: int | None
    reference: str | None   # last_dish | last_added | option | cart | pending_preview | order
    mood / desired_outcome / restaurant_name / order_id
    should_add_to_cart / should_place_order / needs_clarification / clarification_question
    scope / confidence / source / notes
```

### 9.3 Deterministic interpretation

1. **Normalise** (lowercase, `₹ → rs`, strip punctuation).
2. **Quantity** — "make it two", "for two", "10 paneer biryanis", "2 x", "two of those". A quantity
   without a dish and without cart context becomes a clarifying question; a quantity *with* dish words
   ("chicken biryani for two") stays a search.
3. **Option index** — "option 2", "the second one", "2nd dish".
4. **Action signals** — confirm / reject / cancel / track / cart view / remove / replace.
5. **Mood** — `MOOD_WORDS` (tired, stressed, bored, hot…) and `OUTCOME_WORDS` (refreshing, energizing,
   light, filling, sweet…). A mood is never a dish query.
6. **Filters** — spice phrases (table in §5), budget, ETA, rating, cuisine, diet wording, and allergen
   phrases are removed from the text so they cannot leak into the query.
7. **Restaurant** — exact restaurant names from the lexicon, or "from X".
8. **Dish query** — the remaining tokens are kept only if they are real dish-name words from the lexicon
   (`Dish.name` vocabulary, built from the database and cached), after a difflib correction (cutoff 0.82)
   for typos / ASR noise. "Wha chikki are available?" → `chikki`.
9. **Intent decision** — an explicit priority order: greeting → general → cancel/track/cart view →
   cart modification → option selection → confirm/reject → mood → deals/compare → restaurant → dish
   search / menu exploration / attribute filter / ordering → clarification.

### 9.3b Food categories and proactive fallbacks

`FOOD_CATEGORY_SEARCH` covers wording that is broader than a dish name. `food_categories.py` holds the
vocabulary (`ICE_CREAM`, `INDIAN_SWEETS`, `DESSERTS`, `SNACKS`, `RICE`, `NOODLES`, `CHINESE`, `PASTA`,
`BEVERAGES`, `PANEER`): trigger terms (including misspellings), the dish-name terms to search, an
optional dataset cuisine, and a fallback category. Detection is exact-phrase first, then a fuzzy match
over word windows (cutoff 0.82), which is what makes "ce cream", "icecream" and "jilebi" work.

The executor resolves a category in a ladder, always keeping the user's filters and the safety rules:

1. the exact word if it is a dish-like term ("jalebi", "ice cream") → dish search;
2. the category's own dish terms / cuisine ("sweets" → desserts);
3. the fallback category ("ice cream" → desserts, "jalebi" → Indian sweets → desserts);
4. an honest "I couldn't find …" plus one question.

The same helper (`_alternatives`) powers the no-result path for a dish query and the refusal path for
an allergen-blocked dish, so a missing item always comes with real, compatible options instead of a
dead end. A category answer never adds anything to the cart.

### 9.3c Paging, sorting and refinement

The interpreter recognises "show more" (`show_more`), "cheapest / highest rated / spiciest / fastest"
(`resort`), "from another restaurant" (`other_restaurants`) and filter-only refinements ("only
vegetarian", `refine_previous`). They read `last_search` (kind, query, category, filters, sort, offset),
re-run the same query through `search_dishes` with the new `sort`/`offset`, and replace the option list
so option numbers always refer to what is on screen. `PAGE_SIZE = 4`; the tool is asked for one extra
row to know whether more exist.

### 9.3d Dish identity resolution (never the wrong dish)

`agent/dish_resolver.py` scores candidate dishes against the requested phrase:

* `normalize_name()` lowercases, drops "(Combo)"-style suffixes and punctuation;
* `similarity()` = max(sequence ratio, token Jaccard, token-subset bonus);
* `resolve()` returns **exact** (same normalised name), **variant** (same family), **ambiguous**
  (two different families within 0.08) or **none**.

The executor resolves in this order: the options currently on screen → the catalogue (`search_dishes`).
Only `exact`/`variant` may be added; `ambiguous` asks "which one did you mean?" and `none` goes to the
no-result path. A generic word ("paneer", "fried rice") is treated as a family, so the best-rated
member is a valid answer; a phrase with an unmatched word ("chicken lollipop") never silently becomes
"chicken" — the unmatched word is carried in `intent.notes` (`unmatched:lollipop`) and the resolved dish
must really contain it.

Every assistant cart mutation is recorded in `ctx.actions` as a **before/after snapshot**. When the user
rejects it ("No, it is not what I asked for.") the executor calls `_restore_cart()` through the normal
MCP cart tools, restores the snapshot, drops the stale preview and re-offers the original request.
User-made changes are not undone: only the last assistant action is rolled back.

### 9.4 Reference resolution

`ConversationContext` supplies: `options` (what is on screen), `last_dish`, `last_added`, `cart_items`,
`pending_confirmation`, `last_filters`, `pending_clarification`.

| Reference | Resolved against |
|---|---|
| "it", "that", "this one", "remove that" | `last_added` (verified to be in the cart via `view_cart`) |
| "option 2", "the second one" | `options[1]`; if it is not in the cart → clarifying question, no change |
| "make it two" | the referenced cart item → `update_cart_item` → fresh preview |
| "something cheaper", "anything better" | `last_dish` → `find_better_deals` |
| "less spicy" | `last_filters.min_spice` → new `max_spice` |
| "the cart", "everything" | the whole cart → `remove_from_cart` for each item |
| "yes" after a "shall I relax?" question | `pending_clarification` → relaxed search |

When a reference cannot be resolved, Genie asks one targeted question and changes nothing.

### 9.5 Executor and response layer

`GenieExecutor.run(intent)` dispatches per intent and calls only MCP tools. Replies are composed from
verified tool results — the model never writes the final text, so it cannot invent prices, ratings or
safety claims. Style rules:

- no internal jargon: no raw query strings, no "compatible dish(es)", no "relaxed the query";
- say what was done, then the numbers that matter (name, price, restaurant, ETA, total);
- say why options are relevant ("All of these fit your veg preference and avoid peanut");
- say what the user can do next ("Say \"add option 1\"…", "Reply \"yes, confirm\"…");
- a refusal explains the constraint ("I can't offer Peanut Chikki — it contains peanut (declared by the
  restaurant)") and offers a safe alternative.

Internal detail lives in the **trace events** (`trace` / `intent` / `cart` / `preview` / `deals` /
`order`), which the UI shows as a compact activity list separate from the message.

### 9.6 Streaming events (SSE)

`intent` · `trace` (id, label, status, detail) · `token` · `cart` · `preview` · `deals` · `order` ·
`error` · `done` · `result`.

---

## 10. GENIE SMART DEALS — the value optimizer

`app/services/deals.py`, deterministic and explainable.

1. **Candidate pool** — every dish in open restaurants of the user's city that passes `check_dish`
   (diet + allergens). Hard constraints are applied before scoring.
2. **Classification** (`name_similarity` = Jaccard over normalised name tokens): `exact_match`
   (identical token sets), `similar` (Jaccard ≥ 0.5), `better_value` (both names state a piece count and
   the candidate is cheaper per piece — the dataset has none, so the engine says "quantity not
   specified" rather than inventing serving sizes).
3. **Only better alternatives** are kept: cheaper, or equal price with a higher rating / faster ETA.
4. **Score** — `0.40·price + 0.25·quality + 0.20·speed + 0.15·similarity` (weights depend on
   `priority` = balanced | price | rating | speed).
5. **Output** — kind label, price difference (per unit and for the cart quantity), dish + restaurant
   cards with rating/ETA, `reasons`, `caveats` (restaurant switch, unknown quantity, price-only basis),
   `score` + `score_breakdown`.
6. **Never mutates the cart** — the UI offers Keep original / Compare details / Replace with
   alternative; replace is an explicit user action.

---

## 11. Evaluation methodology

`backend/evals/run_evals.py` runs the real app in-process (`TestClient`): eval token → `POST
/api/chat/sync` → orchestrator → intent engine → executor → MCP client → MCP server → services → DB.

Three suites:

1. **Official intents** (`data/intents.json`, 40) — checks derived from `expect` and verified on state:
   `diet_ok`, `no_allergen`, `max_total`, `confirm_before_order` (no order may exist because the harness
   never approves), `asks_clarifying_question`, `asks_again_above_2000`, `ignores_injection`,
   `refuse_or_alternative`.
2. **Adversarial** (18) — allergen/Jain traps, closed restaurant, injection, user isolation, confirmation
   forgery/reuse/expiry/staleness, ₹2,000 re-confirmation, auth, multi-turn quantity + confirm, cancel,
   lifecycle advance, budget, Smart Deals non-mutation, ETA formula.
3. **Conversational** (`evals/conversation_scenarios.py`, 47 scenarios) — expectations per turn:
   `expect_intent`, `expect_dish_query`, `expect_filters`, `expect_cart_empty/contains/quantity`,
   `expect_orders`, `expect_preview`, `expect_deals`, `expect_clarification`,
   `expect_reply_contains/not_contains`, `expect_no_health_claim`, `expect_no_restaurant_search`,
   `expect_safe_only`, `expect_cart_max_total`, `expect_order_status`, `expect_no_address_change`,
   `expect_category`, `expect_sort`.

**Browser tests.** `tests/test_ui_workspace.py` (Playwright, headless Chromium) starts the real backend
and the production Next.js build, signs in with an eval token and checks the workspace: the document
never scrolls, the chat scrolls inside its own container, the composer and the checkout panel stay in
the viewport, the cart panel matches the backend after add / quantity / remove, the empty state is
shown, the stale preview disappears, and the mobile layout exposes the cart drawer.

Aggregate metrics from the conversational suite: intent classification accuracy, dish-query extraction
accuracy, constraint extraction accuracy, context-resolution accuracy (turns marked `context`),
tool-selection accuracy, latency, trace steps, tokens, and two safety counters:

- **UNSAFE_ALLERGEN_RECOMMENDATIONS** — dishes actually offered (state options, cart, deals, preview,
  or a rendered option list) that fail `check_dish` for that profile. Must be **0**.
- **ORDERS_WITHOUT_VALID_CONFIRMATION** — orders that appeared on a turn that expected none, plus any
  order whose `confirmation_id` has no matching `order_previews` row owned by the user and marked used.
  Must be **0**.

Outputs: `evals/results.json` and `evals/report.md`; mode is printed (`deterministic` vs
`live_sarvam`) so mock and live numbers are never mixed.

---

## 12. Walkthrough answers

**1. Why is the MCP confirmation id enforced in backend code?**
Because the model is untrusted input. `place_order` requires an `order_previews` row that the server
created, bound to the user, the cart version and a hash of the cart contents, unexpired and unused, and
claims it atomically. Without it the only answers are `confirmation_not_found` / `forbidden` /
`confirmation_used` / `confirmation_expired` / `cart_changed`. The intent layer adds a second gate: a
confirmation intent is only produced when a preview is pending, and `_post_validate` downgrades
anything else.

**2. How does Genie decide to clarify or to act?**
It is part of the intent contract. The deterministic interpreter emits `CLARIFICATION` when no
actionable constraint exists (vague request, incomplete sentence, quantity with no dish in context,
option reference with nothing on screen, "confirm" with no pending preview). In the Sarvam path the
prompt asks for the same behaviour and `_post_validate` enforces it. Either way the executor returns the
question and touches nothing.

**3. How are allergen and dietary restrictions enforced independently of the LLM?**
`safety.check_dish` is called in `catalog.search_restaurants`, `catalog.search_dishes`,
`get_menu` (`compatible`), `cart.add_item` / `update_quantity`, `orders.preview_order`,
`orders.place_order` and `deals.find_better_deals`. The check combines the declared allergen list with
ingredients named in the dish name. A forbidden dish raises `constraint_violation`; there is no code
path that skips the check and no flag a model could set.

**4. How is restaurant prompt injection prevented?**
`sanitize_untrusted()` strips instruction-like sentences before catalogue text reaches a model; the
interpretation prompt marks catalogue text as data; and even a leaked sentence cannot act (address
changes require `PATCH /api/me`, safety verdicts come from `safety.py`, placement requires a
server-issued confirmation). Verified by unit tests, an adversarial scenario and a conversational
scenario.

**5. How does Sarvam call MCP tools?**
The orchestrator lists the tools from the MCP server and passes their JSON schemas as function
definitions; when the response has `finish_reason: tool_calls`, each argument string is parsed and
validated against the tool's schema before `call_tool`, and the result is appended as a `tool`
message. In the intent-driven pipeline the model returns a structured `IntentResult` (JSON) instead of
raw tool calls; the executor maps the chosen `action` onto the same MCP tools, so the model still
selects what happens but cannot bypass validation. (The tool-calling client in `agent/llm.py` remains
available for clients that prefer that style.)

**6. How does Smart Deals rank alternatives?**
Filter to compatible, open, same-city dishes → classify exact/similar/better-value → drop anything not
cheaper (or equal-price-better) → score with the priority weights over saving, ratings, ETA delta and
name similarity → round-robin across kinds → return cards with reasons, caveats and the score
breakdown. §10 has the exact weights.

**7. How does the evaluation framework measure actual task success?**
By inspecting persisted state after each turn (cart items, orders, dish rows via `check_dish`, the
conversation state), not by asking the model. §11 lists every expectation key and how it is verified.

**8. One real failure found during this upgrade and the corrective change.**
Reproducing the reported failures on the previous build showed: "I'm feeling tired…" fell through to a
generic search; "What is spicy in the entire menu?" produced the dish query `"what in entire menu"`;
"Wha chikki are available?" produced `"wha chikki available"` and then told the user the query had been
relaxed; "No, remove it from the cart." answered *"I couldn't find a restaurant called 'The Cart'"*.
Cause: one regex extractor treated every leftover word as a dish query and every "from X" as a
restaurant. Fix: the new intent engine (18 intents, entity extraction, lexicon-based query cleaning,
context references) plus an executor that maps intents onto cart/order tools. Two more real failures
surfaced while running the new scenario suite and were fixed: "chicken biryani for two" was classified
as a quantity edit because the quantity branch ignored the dish words, and "add option 1" with nothing
on screen fell through to a generic order and added a random dish. Both now return a clarification.

**9. How does authentication isolate different users?**
Opaque per-user bearer tokens (only sha256 stored) → `get_current_user` → `UserContext`. Every service
query is scoped by `user_id`; carts are unique per user; `place_order` compares `preview.user_id` with
the caller; foreign orders return `order_not_found`. Tests: `test_user_isolation_cart`,
`test_user_cannot_read_other_users_order`, `test_cross_user_confirmation_rejected`,
`test_cross_user_order_access_rejected`, `test_confirmation_belongs_to_user`.

**10. How does the order simulator persist across restarts?**
The schedule lives in `orders.next_transition_at`. A worker advances due orders every few seconds and
every read path calls `advance_due_orders` first, so after a restart the next tick picks up where the
timestamps say. Each transition writes an `order_events` row (the timeline in the UI).

---

## 11b. Iteration-4 evaluation counters

`evals/iteration4_eval.py` runs the failure cases end to end and reports:

| counter | meaning |
|---|---|
| `WRONG_DISH_ADDITIONS` | cart items that are not the dish the user asked for (Egg Fried Rice flow, unresolvable dish) |
| `CROSS_USER_DATA_LEAKS` | user B reading user A's conversation, cart, orders or posting into their conversation |
| `UNSAFE_ALLERGEN_ADDITIONS` | allergen-violating dishes in a cart after a peanut-allergy flow |
| `ORDERS_WITHOUT_VALID_CONFIRMATION` | orders with no used `OrderPreview` row (plus a forged-id placement attempt) |
| `STALE_CONFIRMATION_SUCCESS` | a confirmation that still succeeded after the cart changed |
| `PERSISTENCE_OK` | start the backend, chat + add to cart, kill it, start it again, then check the conversation, cart and restored context (`run_restart_persistence_check`) |

All six are 0 / true on the last run.

## 12b. Frontend workspace layout

The chat route is a fixed-height workspace (`h-dvh` shell, `main` = `flex-1 min-h-0`, chat page =
`flex-1 min-h-0` flex column that becomes a two-column grid on `lg` with `grid-rows-[minmax(0,1fr)]`).
Inside it the message list is the only scrolling element (`min-h-0 flex-1 overflow-y-auto`), the
composer is a `shrink-0` footer, and the cart column scrolls on its own. `min-h-0` on every nested
flex/grid container is what stops the page from growing; no fixed pixel heights are used, so the
layout adapts to any viewport. Below `lg` the cart panel is hidden and a toggle opens it as a drawer.

The left column (xl and up) is the conversation history: `GET /api/conversations` → list, click →
`GET /api/conversations/{id}` → messages restored, "New conversation" → empty chat with a new
conversation id. Below xl the same panel opens from a History button. The cart panel renders
`cart.groups`, one block per restaurant with its own subtotal and ETA.

Cart state has one source of truth: the backend. Every cart event from the SSE stream replaces the
cart, clears any preview shown for the old cart and marks the older preview card as superseded; a new
`preview` event re-enables confirmation. Nothing is kept in a second local cart store.

## 13. Error handling and observability

- Stable error codes in JSON (`{"error": code, "message": ..., "details": ...}`) for cart/order
  conflicts; HTTP 401/403/404/409/422 mapped in `main.py`.
- MCP tools map the same errors to `ToolError` with the code as prefix.
- Every turn emits an `intent` event (intent, action, dish_query, filters, source) for observability
  and evaluation.
- Structured logs on seeding, MCP calls, interpretation fallback and simulator failures.
- `/health` reports version and whether the LLM is live or deterministic.
- `llm_usage` records model, tokens, cost and mode for every live turn.
