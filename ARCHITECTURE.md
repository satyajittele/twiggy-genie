# Architecture

## Overview

```mermaid
flowchart LR
  Web["Genie website<br/>(React)"] -- "POST /api/chat (SSE)" --> Agent["Genie agent<br/>agent.py"]
  Web -- "REST /api/*" --> Shop
  Friend["Friend with a<br/>group link"] -- "/api/group/:code" --> Shop
  Ext["Claude, Cursor,<br/>MCP Inspector"] -- "POST /mcp + bearer token" --> MCP["MCP server<br/>mcp_server.py"]
  Agent -- "MCP client, in memory" --> MCP
  Agent -. "plan" .-> LLM["LLM planner<br/>Gemini, Groq, OpenRouter"]
  Agent -. "if all fail" .-> Rules["Rule planner<br/>rule_planner.py"]
  MCP --> Shop["Commerce<br/>commerce.py"]
  Shop --> Guard["Guardrails<br/>guardrails.py"]
  Shop --> DB[("Postgres")]
  Sim["Order simulator<br/>simulator.py"] --> DB
  Sim -- "status events (SSE)" --> Web
```

The server is Python (FastAPI). Every way of ordering ends in the same functions in `commerce.py`, which apply the
same rules from `guardrails.py`.

| File | Responsibility |
|---|---|
| `app/guardrails.py` | Diet and allergen rules. Pure functions |
| `app/commerce.py` | Search, menus, cart, confirmation flow, orders |
| `app/simulator.py` | Order lifecycle |
| `app/models.py` | The typed results, published as MCP output schemas |
| `app/mcp_server.py` | The MCP tools |
| `app/nlu.py` | What code reads from a message itself: allergens, limits, yes and no, ask or act |
| `app/agent.py` | One chat turn, and the gates around the planner |
| `app/llm_planner.py`, `app/llm.py` | The tool-calling loop, and the streaming client with failover |
| `app/rule_planner.py` | Planning without an LLM |
| `app/auth.py` | Passwords, tokens, profiles, route checks |
| `app/main.py` | HTTP routes |

## Data model

```mermaid
erDiagram
  users ||--o{ auth_tokens : has
  users ||--o{ cart_items : "one cart"
  users ||--o{ orders : places
  users ||--o{ confirmations : receives
  users ||--o{ conversations : has
  users ||--o{ group_links : shares
  restaurants ||--o{ dishes : serves
  restaurants ||--o{ orders : receives
  dishes ||--o{ cart_items : "is in"
  orders ||--|{ order_items : contains
  orders ||--|{ order_events : "history"
  confirmations |o--o| orders : "becomes"
```

- `cart_items` is keyed by user, dish and `added_by`, so a friend's line stays separate from the host's.
- `order_items` copies name and price, so old orders do not change when a menu does.
- `confirmations` stores a hash of the previewed cart, a stage (1 or 2), an expiry and `used_at`.
- `restaurants.raw_description` keeps the untrusted text. No query result that leaves the server includes it.

## Decisions

### Why the confirmation id lives in code

A prompt that says "always ask first" is a request, not a guarantee. Models forget, and text in the data can
talk them out of it. So ordering needs something a model cannot make up: a random id that only `preview_order`
creates, stored in the database. `place_order` checks, in one transaction, that the id

1. exists and belongs to this user,
2. is not used and not expired,
3. matches the cart as it is now, by hash of items, quantities, prices and address.

It then checks opening, diet and allergens once more. A row lock on the user makes parallel calls wait, so a
double click places one order.

Above ₹2,000 or above the user's budget, a stage 1 id is swapped for a stage 2 id instead of placing the order.

**Limit:** the server cannot see whether a third-party assistant really asked its user. It can only force two
separate steps and explain them. In Genie the guarantee is complete: the LLM is never offered `place_order`, and
only `Turn.run()` reaches it, when the user's own message is a clean yes. "Yes but make it two" is not one.

### How Genie decides to ask or act

`clarifying_question()` in `nlu.py`. It asks only when acting would be a pure guess: "make it two" with an empty
cart, or "something nice" without any hint. Otherwise it acts, because a cart is easy to change and nothing is
ordered without a yes. It never asks twice in a row.

The rule planner changes the cart only for a request it understood. An unknown dish ("uthappa"), an unclear message or a
plain question ("do you have manchurian?") gets a list of choices and leaves the cart alone.

### Guardrails

- **One rule function.** `check_dish()` is used by search, menus, add, preview and place.
- **Chat can only tighten.** "No peanuts" is read from the message by code and added to every later tool call,
  even if the model leaves it out. A chat message can never loosen the profile.
- **MCP tokens cannot edit the profile.** Otherwise an assistant could be talked into removing an allergy.
- **MCP tokens are short-lived.** They work for one day and can be cancelled on the website, with immediate effect. Tokens
  from `/api/eval/token` last 60 days, because those test users have no login to create a new one with.
- **Offers come from tools.** When nothing matches, `search_restaurants` returns the closest dishes that exist and are
  safe, and code writes that list into the reply. Questions like "suggest a dessert" are answered by code from a search.
  The evals showed that a model left to itself invents dishes.
- **Fish Fry** has no allergen tag in the dataset, so dish names are checked as well.

### Keeping users apart

No tool or function takes a user id from a request. The user always comes from the token. One MCP server object serves
everyone, and the current user travels in a `ContextVar`, of which every request has its own copy. A test lets 20
users call `/mcp` at the same moment and checks that each sees only their own cart.

### Prompt injection

8 of the 120 descriptions contain instructions. Filtering text with patterns can always be bypassed, so the
description is not filtered but withheld. Clients get one rebuilt from the cuisine and city. The attacks also have
nothing to hold on to: no tool takes an address, "pre-approved" does not create a confirmation id, and opening
status comes from the `is_open` column. A `content_flagged` field shows that something was withheld.

### Order simulator

Status is computed from the time since the order was placed, and stored when it is read. A restart or a sleeping
server therefore loses nothing. Timers exist only to push changes to open tabs on time.

### ETA

`prep_minutes` + distance (haversine) at 25 km/h, rounded up. For a cart, the slowest dish counts, because dishes
are cooked in parallel.

## Trade-offs

| Choice | Gain | Cost |
|---|---|---|
| One process for API, MCP and agent | One deploy, no network between agent and tools | Parts cannot scale separately |
| Python server, React website | Official MCP SDK and typed schemas from Python types, and a responsive chat page | Two languages, and Node is needed to build the website |
| Stateless MCP with JSON answers | Survives restarts, works with simple clients | No server-initiated messages |
| Bearer tokens instead of OAuth | Matches the required contract, easy to test | Claude's web connector needs OAuth, so Claude Desktop uses `mcp-remote` |
| Rule planner as fallback | The live link works when a free LLM quota runs out | A second planner to maintain, with a narrower understanding |
| Own agent loop instead of a framework | The gates are visible in one file | Retries and streaming are our own code |
| PGlite locally, Supabase Postgres in production | No Postgres to install, same SQL and same driver | The local one is a single connection, so it cannot show pool problems |
| Events and rate limits in memory | No Redis | Only correct with a single server instance |
| `is_open` decides, `open_hours` is only shown | Follows the dataset notes, and tests can run at any hour | Not realistic at 3 am |

## With more time

OAuth for one-click connectors, an eval set with unseen wording, Postgres `LISTEN/NOTIFY` for several instances,
and a map-based address instead of areas.
