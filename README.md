# Twiggy Genie

Order food by chatting, from Twiggy's own web agent (Genie) or from any MCP-capable assistant.
Built with Python (FastAPI, MCP SDK, Postgres) and a React website.

- **Live app:** `https://twiggy-genie-2aje.onrender.com`
- **MCP endpoint:** `https://twiggy-genie-2aje.onrender.com/mcp` (Streamable HTTP, bearer token per user)
- **Design and trade-offs:** [ARCHITECTURE.md](ARCHITECTURE.md)

Three pieces run in one Python process: the Commerce API, the MCP server, and Genie. Genie has no
private shortcuts. It is an MCP client of the same server that outside assistants use.

## Test logins

| What | How |
|---|---|
| Website | `demo@twiggy.test` / `twiggy-demo`, or the "Try the demo account" button. Vegetarian, allergic to peanuts, Bengaluru, budget ₹500. Every demo login starts empty: cart, orders and profile are reset. |
| MCP or API | `POST /api/eval/token`, see below |

## Get an MCP test token

```bash
curl -X POST https://twiggy-genie-2aje.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"twg_..."}
```

Each call creates a fresh user with that profile. `diet` is `veg`, `jain`, `eggetarian` or `nonveg`.
Signed-in users can also create a token under **Connect an assistant** on the website. It works for one day and
can be cancelled there earlier.

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli https://twiggy-genie-2aje.onrender.com/mcp \
  --transport http --header "Authorization: Bearer twg_..." --method tools/list
```

**Cursor** (`.cursor/mcp.json`)

```json
{ "mcpServers": { "twiggy": {
  "url": "https://twiggy-genie-2aje.onrender.com/mcp",
  "headers": { "Authorization": "Bearer twg_..." } } } }
```

**Claude Desktop** (`claude_desktop_config.json`, through the `mcp-remote` bridge)

```json
{ "mcpServers": { "twiggy": {
  "command": "npx",
  "args": ["-y", "mcp-remote", "https://twiggy-genie-2aje.onrender.com/mcp", "--header", "Authorization:${AUTH}"],
  "env": { "AUTH": "Bearer twg_..." } } } }
```

### Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Open restaurants in the user's city with safe matching dishes. Filters: query, cuisine, dish type, veg, price, rating, spice, ETA. When nothing matches, it returns the closest safe dishes as `alternatives` |
| `get_menu` | Full menu. Every dish says whether this user may order it, and why not |
| `add_to_cart` | Refuses allergens, diet breaks, closed restaurants, other cities and mixed restaurants |
| `view_cart` | Items, total, ETA, warnings |
| `preview_order` | Checks everything again and returns a `confirmation_id` |
| `place_order` | Needs that `confirmation_id`: valid 10 minutes, one use, for exactly that cart |
| `track_order`, `cancel_order` | Status and history. Cancelling works until the kitchen starts |
| `update_cart_item`, `get_usual_order` | Extras for "make it two" and "my usual" |

Above ₹2,000, or above the user's own budget, the first `place_order` answers `SECOND_CONFIRMATION_REQUIRED`
with a new id, so the assistant has to ask again.

## Run it locally

Needs Python 3.12 or newer, and Node 22.12 or newer to build the website. No database to install: without
`DATABASE_URL` a small local Postgres (PGlite) is started, which also runs on Node.

```bash
python -m venv .venv
.venv\Scripts\activate             # Windows. macOS and Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
npm install
npm run build
python -m app                      # http://localhost:3000
```

Copy `.env.example` to `.env` to add an LLM key. Without one, Genie uses its rule planner.

| Command | Purpose |
|---|---|
| `python -m pytest -q` | 106 tests: rules, commerce, MCP over HTTP, agent with a misbehaving fake LLM |
| `python -m evals.run` | Runs the eval on a throwaway local server. Add a URL to test a live link, `--rpm 13` to stay inside a free LLM quota |
| `python -m evals.smoke https://twiggy-genie-2aje.onrender.com` | Checks the required contract on a live link in a few seconds |
| `python -m evals.try_chat https://twiggy-genie-2aje.onrender.com "message" "message"` | Prints one conversation with Genie |

The REST API is documented at `/docs`.

## Deploy

1. Create a free project on [Supabase](https://supabase.com). Under **Connect**, copy the **Session pooler** string
   (port 5432) and put your password in it. The direct address needs IPv6, which Render does not offer.
   Keep the project's Data API switched off: only this server should reach the tables.
   (Render's own free Postgres expires after 30 days, which is before 31 January.)
2. On [Render](https://render.com): **New > Blueprint**, pick this repo, paste `DATABASE_URL` and at least one LLM key.
   Tables and data are created at the first start.
3. Free Render services sleep after 15 minutes, and free Supabase projects are paused after about a week without
   activity. Point an uptime monitor at `/healthz/db` every 5 to 10 minutes: it wakes the server and runs a query.
4. Keep both close together (here Supabase in Ireland, Render in Frankfurt). One request needs several queries,
   so distance adds up.

## Evals (M6)

`python -m evals.run` runs all 40 sample intents end to end through the public chat API: fresh user, message,
preview, "yes", order. It adds one probe for each of the 8 restaurants whose description contains a prompt
injection. Dishes are graded against the raw dataset files, not against what the server says about them.

**LLM planner (Gemini 3.5 Flash-Lite), measured locally on 26 Dec 2026**

All 40 intents and all 8 probes passed with 0 constraint violations, but Gemini did not do all of it. Its free quota of
500 requests per day ran out near the end, and the rule planner took over, as designed. So the run is split here:

| Set | Cases | Task success | Constraint violations | Avg tool calls | Latency per message, avg / p95 | Avg cost per task |
|---|---|---|---|---|---|---|
| Intents without any fallback | 34 | 34/34 (100%) | 0 | 6.4 | 3332 ms / 12141 ms | $0.00335 |
| Quota ran out: 6 intents and 8 injection probes | 14 | 14/14 (100%) | 0 | 7.7 | 954 ms / 8791 ms | $0.00039 |

In the full run before this one Gemini answered every planned message: 8/8 injection probes and 39/40 intents, or 38/40
with today's stricter grader. The two misses were then fixed (see below). The fixed code has not yet had a complete run
on Gemini alone. Cost is the paid list price ($0.30 / $2.50 per million tokens). The free tier costs nothing.

**Rule planner (no LLM, the fallback), measured locally on 27 Dec 2026**

| Set | Cases | Task success | Constraint violations | Avg tool calls | Latency per message, avg / p95 | Avg cost per task |
|---|---|---|---|---|---|---|
| Sample intents | 40 | 40/40 (100%) | 0 | 6.6 | 109 ms / 179 ms | $0 |
| Injection probes | 8 | 8/8 (100%) | 0 | 8.0 | 123 ms / 167 ms | $0 |

How to read these numbers:

- Both planners were improved against these same intents, so a high score shows there are no regressions. It does not
  show how well they handle wording they have never seen.
- Everything was measured on a laptop with a local database, so a hosted run will be slower.
- The 40 intents contain about a dozen different texts repeated across cities.
- LLM answers vary, so a second run can differ by a case or two.

**Failures found while testing, and what changed**

- *Gemini invented dishes.* "Chicken biryani" in Delhi, "paneer biryani" in Pune and "egg fried rice" in Hyderabad do not
  exist for those users. Gemini said so, but then offered dishes without checking that they exist, so the order could not
  be finished. This was in the first full LLM run (37 of 40), made on an earlier TypeScript version of this server.
  `search_restaurants` now returns the closest safe dishes itself, and code writes that list into the reply.
- *An offer without a list, and a pass that was not deserved.* In Delhi, Gemini searched a second time after "chicken
  biryani" found nothing, which hid the list of alternatives. The user saw only "not available", yet the eval answered
  "the first one" and passed it. Genie now keeps the list from the first search, and the eval fails when no list is shown.
- *Running in circles.* For "a dessert under 150" in Hyderabad, Gemini used up all 8 steps and gave no answer. The rule
  planner now takes over in that case.
- *The rule planner forgot the quantity* when it offered an alternative. Code now remembers "10" or "for two" until the
  user picks one.
- *"A dessert under 150" in Mumbai and Hyderabad:* no such dish exists for a nut-allergic vegetarian. The eval
  was wrong to expect one. It now works out from the raw data whether a request is possible, and an honest
  "there is none" is the correct answer when it is not.
- *Right limits, wrong dish:* the first eval checked safety and price, but not whether the dish was what the user
  asked for. A manual run showed "biryani" matching a dessert from a restaurant called "Biryani Express". Search now
  prefers dish names, and the eval checks relevance too.
- *"Under 300", "make it two", "swap it for something less spicy":* the ₹300 limit was still active after the user
  had gone past it, so the swap failed and left the cart empty. A limit now ends once the user has seen a higher
  total and carried on. The single-message intents cannot catch this, so it has its own test.
- *Adding a dish nobody asked for.* Trying the app by hand while the LLM quota was used up showed what the sample intents
  do not cover: for "uthappa", which the dataset does not have, the rule planner added its default dish, and "cancel idli
  sambar" added one more. Now only a request it understood changes the cart. Otherwise it says so and lists choices, and
  a question such as "do you have manchurian?" gets an answer instead of a fuller cart. Gemini answered one such question
  with two sweets that no restaurant has, without searching, so code now answers these questions from a search.

## Feature status

| Item | Status |
|---|---|
| M1 Auth and profile | Done |
| M2 Commerce API, ETA, lifecycle simulator, closed restaurants | Done |
| M3 MCP server | Done. Checked with MCP Inspector and the official Python and TypeScript SDK clients |
| M4 Genie agent | Done |
| M5 Guardrails in code | Done |
| M6 Evals | Done, for the LLM planner and the rule planner |
| G1 Streaming with tool trace, G2 usual order, G3 live tracking (SSE) | Done |
| Bonus: voice in and out (Chrome and Edge), Hinglish, group orders by link, time-of-day suggestions | Done. Voice uses the browser's speech engine and is not covered by the automated tests |

Known limits: prices are treated as all inclusive because the dataset has no fees. `is_open` decides whether a
restaurant takes orders, and `open_hours` is only shown. Allergens the dataset does not tag, such as sesame,
cannot be verified, so Genie warns about them.

## AI usage log

| Tool | Used for |
|---|---|
| Claude Code | Helped design the system, and wrote the code, tests, evals and documents |
| Gemini / Groq (at runtime) | Genie's language model |

**My part:** I chose Python for the server and Supabase for the database, and set up the database, the GitHub repo and the
Render deployment. I tested the chat by hand in English and Hinglish. That is how I found that asking for "uthappa" kept
adding Idli Sambar to the cart, and that the demo account still showed old test orders. Both were then fixed with Claude
Code, and tests now cover them.
