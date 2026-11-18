# Snapshot

A live word cloud of what the internet is talking about right now. A small Python server polls ten
trending sources every minute (Hacker News, Lemmy, Reddit, X, Google Trends, Google News, YouTube, Twitch,
Mastodon, Bluesky), finds words that repeat across separate stories, scores them against
their own recent history, and serves the result to a single-page frontend (`index.html`). A word's
size shows how far it is above its usual level, its gray shows whether it is still climbing, and a
vermilion tint marks the biggest movers of the last ~15 minutes. Clicking a word opens a card with
the headlines behind it.

Deployed on Fly.io (`fly.toml`, app `smltr-snapshot`) as one always-on machine with a persistent
volume at `/data`. Personal-use license; closed source.

## Running

- Server: `python3 server.py` → http://127.0.0.1:8765 (also the `snapshot` entry in `.claude/launch.json`).
  Env: `PORT`, `HOST`, `SEEN_FILE` (default `./seen.json`), `RAW_DIR` (default `raw/` next to `SEEN_FILE`),
  `DB_FILE` (default `snapshot.db` next to `SEEN_FILE`), `BODIES_DIR` (default `bodies/` next to `SEEN_FILE`),
  `MODEL_DIR` (default `./model`), `ANALYTICS_FILE` (default `analytics.db` next to `SEEN_FILE`), `STATS_PASSWORD` (the `/stats` page's password, a Fly secret set by Sam; no page without it), `STATS_KEY` (a read-only
  key for `/stats.json`, which `stats.py` sends; a Fly secret set by Sam, kept locally in `~/.config/snapshot/stats_key`; no `/stats.json` without it).
- Source credentials (all optional; a source without its credentials is left out of the page's source list): `REDDIT_CLIENT_ID`/`REDDIT_CLIENT_SECRET`,
  `X_BEARER_TOKEN`, `YOUTUBE_API_KEY`, `TWITCH_CLIENT_ID`/`TWITCH_CLIENT_SECRET`, `GTRENDS_GEO`.
- Off-site copies (optional, `offsite.py`): `R2_ENDPOINT`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (Fly secrets, set by Sam). Without all four the server says "off-site copies: off" and carries on.
- Optional embeddings: `pip install -r requirements.txt && python3 embed.py --fetch` (saves the model to `model/`).
- Tests: `python3 -m unittest discover tests` (embedding tests skip without the model, the page tests without Playwright and Google Chrome; the type check skips without
  mypy). Dev tools: `pip install -r requirements-dev.txt` (mypy, coverage, playwright); `mypy` alone runs the type check.
- Metrics: `python3 metrics.py` replays the last 24h of the fact store (`DB_FILE`, or `--raw DIR` for a raw log)
  and reports stability; run it before and after
  any scoring change and compare the `--json` output.

## Architecture

Currently mostly Python stdlib, with the optional `embed.py` using numpy + model2vec; third-party
dependencies are fine where they help. No frontend build step.

| File | Role |
|---|---|
| `server.py` | HTTP server + background poller thread; rolling window; restart seeding (`seed_stories`); replay. Saves each poll's cloud to `snapshot.json` next to `SEEN_FILE` (`save_snapshot`, whole or not at all) and serves it on a restart, marked `restored`, until its own first poll (`load_snapshot`; not if over `RESTORE_MAX`, 1h, old). Serves `/api/cloud` (204 for `?since=` the latest `updated`; 503 only before a first start's first poll; everything sent `Cache-Control: no-cache`), `/og.png` (the link preview), `POST /api/hit`, `/stats` and `/stats.json` (analytics.py) and only the files in `STATIC`: `index.html`, the app manifest and icons. |
| `memory.py` | Word and headline memory, shared by every visitor: `mark_seen` (words, kept in `SEEN_FILE`, with the tau constants and `SEEN_FORGET`), `mark_stories` (headlines by URL, in memory only; with `track_feed`, each headline's times by source and URL in `story_times`: oldest and newest publish time, and when it came back after `BACK_AFTER`), `reset()` for replays, `reset_stories()`. Module state (`seen`, `learned`: the rules its levels were learned under, `last_batch`, `story_seen`) behind `lock`. |
| `sources.py` | One fetcher per source, each returning its list in the source's order as item schema v1: `[{url, title, value?, about?, since?, extra?}]`, facts only. `SOURCES` lists `(id, name, fn)` in display order. Raises `NotConfigured` when credentials are missing. All requests go through `get()`, which gives up on a response after `REQUEST_DEADLINE` (30s; `TIMEOUT` is per read) and records each raw response inside `recording()` (an error's page and `Retry-After` too), with credentials blanked (`redact()` in URLs, `scrub()` of our keys and tokens in bodies) and secret requests (Reddit's token) never recorded. One Hacker News story failing leaves out that story, not the list. |
| `schema.py` | Item schema v1 (`SCHEMA`), typed as `Item`; fetchers build items with `item()`, which leaves out what a source didn't say; `valid()` checks an item's shape (a web url, a title with words, numbers as numbers), and the poller drops any that fail. `view(sid, items)` makes the working items scoring and the page use (`{title, url, meta, value, ts, desc, story?}`: display text, cleaned titles, the Trends headline share); `upgrade()` reads raw-log lines from before v1. Twitch is read one game at a time (one working item and one story per game), so it can only confirm a game other sources carry. |
| `analytics.py` | Our own visit counting, no cookies: the page's beacons (`POST /api/hit`: a view with its referrer's host or `?ref=` tag, a card opened, a story clicked through by source, an install) stored in `ANALYTICS_FILE` with a visitor id hashed from IP + browser string and a salt new every UTC day (old salts deleted; IPs and browser strings never stored). Bots and floods (over 300 a visitor a day) are dropped. "Watching now" counts pages whose 10s check came in the last 30s, in memory. `report()`/`page()` make the private `/stats` page: a sign-in form a password manager can fill (`sign_in_page()`), then a cookie for `/stats` only, 30 days, its value a hash of `STATS_PASSWORD` (`session()`), so changing the password signs everyone out; 404 when unset. Visitors still get no cookies. `/stats.json` is `report()` for a `Bearer` `STATS_KEY` (`key_ok()`), and that key opens nothing else. |
| `blocklist.py` | Words and headlines never shown (slurs, the crudest profanity, porn sites): `blocked(word)` by stem or exact word, hyphenated parts one by one; `headline_blocked(title)`, remembered by title (a fifth of a replay's time otherwise). `server.score()` drops any headline with a blocked word before scoring, so neither it nor its words reach the cloud or a card (2 of 2,731 headlines over 48h on 2026-11-15), and checks each word again on the way out. |
| `cloud.py` | Scoring: tokenize titles, compute each item's *pull*; keep words found in 2+ separate stories (one headline seen twice is one story: `story_keys()` gives a headline of `SAME_HEADLINE` (6)+ words whose words are all in another's, in the same event, that one's story, so a headline on HN and Mastodon, or a Google News article Trends also lists, can't bring in all its words; shorter titles are labels, trends and Twitch games, that still confirm), boost by number of sources with `spread()` (1, 2, 2.5, 2.75…: the second source doubles). `RULES_VERSION` must be bumped whenever scoring changes. |
| `embed.py` | Optional static-embedding model (potion-retrieval-32M, int8, 256 dims). Groups headlines into *events* via average-linkage clustering, so words count only within events they repeat in. |
| `store.py` | The fact store (SQLite, WAL, the poller its only writer): `items` (each headline's v1 facts, stored once; a reworded one is a new item) and `fetches` (every poll of every source, failures included, its list as `[[item id, value], ...]`, or `same_as` an identical earlier list). Append-only. `Store.read()` gives fetches back exactly as fetched. |
| `tracker.py` | Persistent events (Phase 2): `Tracker.step()` turns each poll's clusters into events with lasting ids. An event owns its headlines by URL; a new headline joins the event owning most of its cluster if at least `JOIN` (0.4) alike by embedding and `SIG_JOIN` (0.1) by signature (so a second ground stop isn't swallowed by the first), 2+ far ones fork a child event (`parent`), and an event ends `GRACE` after its last headline left the window. For `REVIVE` (24h) after, 2+ new headlines matching it by signature (0.4) and embedding (0.7) bring it back with its id (in memory only: after a restart, only events that end from then on). `measure()` scores each event every poll: summed pull, running averages over 6h/1h/15m (same spans as words), surge, sources, new headlines in 15m and E1's jump; recorded only, nothing on the page reads it yet. `name()` records each event's signature when it changes (checked every 5 minutes). `load()`/`save()` keep them in the fact store's file (`events`, `event_members`, `event_signatures`, and `event_scores` every 5 minutes), tagged with `rules()`, so ids and levels survive restarts. Conclusions, not facts: rebuildable. |
| `signature.py` | Event signatures: the few words an event's headlines share that set it apart from the window's other events (class-based TF-IDF, names kept whole, only words 2+ headlines use, up to 6), e.g. "Jake Bauers × Brewers × Red Sox × deal". Shown on the page as each event's anchor until 2026-11-14 (to revisit); tested in E2. `weights()`/`similarity()` compare headlines by those rare words, which the tracker uses for joining and reviving (E3). |
| `preview.py`, `fonts/` | The link preview: `render()` draws the live cloud as a 1200x630 PNG with Pillow (the 25 words the page draws biggest, stepped back like the page's by `steps()`, a Python copy of the page's `stepped()` to keep in step with it; the page's dark colors, Inter Tight from `fonts/`, OFL), served at `/og.png` and redrawn at most every 5 minutes (`server.PREVIEW_EVERY`). The page's `og:`/`twitter:` tags point at it; the server stamps that URL with the current 5-minute window (`?t=`) as it serves `index.html`, so platforms that cache by URL show a fresh picture. Without Pillow there is no picture and `/og.png` is a 404. |
| `offsite.py` | Off-site copies in Cloudflare R2 (any S3-compatible bucket), from a thread of its own: every finished raw-log hour (`raw/`, kept forever: enough to rebuild the fact store through `backfill()`), and a `VACUUM INTO` copy of the fact store once a UTC day (`db/daily/`, last 7) plus the first of each month for good (`db/monthly/`), skipped while the volume lacks room for the copy and 100MB besides (`room_needed()`). Requests are signed here (AWS Signature V4, stdlib, tested against AWS's examples); the key and secret never appear in a log line. Off unless the four `R2_*` settings are set. |
| `rawlog.py` | Append-only log of every successful fetch (v1 facts, tagged with the schema version) as hourly JSONL files, xz-compressed after the hour, kept 30 days. A line cut by a crash (mid-letter too) is skipped and the next write starts its own line; a damaged `.xz` gives what it has. Feeds the fact store's startup backfill, and restarts and replays when the store can't be opened. |
| `metrics.py` | Phase 0 measurement (dev tool, not deployed): replays the fact store (or a raw log) through the current rules poll by poll, with in-process memory only, and reports event id churn, blink-outs and top-word visibility per hour. `--no-track` replays with each poll's clusters as events (the rules before Phase 2). `python3 metrics.py --hours 24 [--db FILE \| --raw DIR] [--no-track] [--json]`. |
| `stats.py` | The `/stats` report in a terminal (dev tool, not deployed): reads `/stats.json` with the key from `SNAPSHOT_STATS_KEY` or `~/.config/snapshot/stats_key`, never from the command line or in an error. `python3 stats.py [--url URL] [--json]`. |
| `loadtest.py` | Load test (dev tool, not deployed): simulated viewers doing what the page does (load once, then the 10s `?since=` check, fetching each new cloud), ramped up to `--viewers`, reporting requests/s, latency percentiles and errors every 10s. `python3 loadtest.py --url URL --viewers N --ramp S --hold S [--json FILE]`. |
| `early.py` | Experiment E1 (dev tool, not deployed; see `EXPERIMENTS.md`): replays the fact store (or a raw log) via `metrics.polls()`, follows events across polls, scores each new one, and each sudden jump in an existing one, at 15/30/60 minutes (surprise, spread, acceleration, path, size) and labels whether it blew up within 6h. `python3 early.py --hours 24 [--db FILE \| --raw DIR] [--trace TEXT] [--baselines] [--json]`. |
| `experiments/` | Dev-only scripts and data for `EXPERIMENTS.md` (not deployed; may need extra packages, e.g. sentence-transformers). `EXPERIMENTS.md` opens with a table of each script, what it runs on and needs. |
| `index.html` | The whole frontend (HTML/CSS/JS inline). Checks `/api/cloud?since=<updated>` every 10s and when the page comes back into view (the server answers 204 until a newer cloud is out; a check unanswered after 15s is dropped; a failed one keeps the cloud and its time and says the server is unreachable; a `restored` cloud says "Restarting" instead of "Live"), draws each new cloud afresh (packed from scratch to the window's shape by each word's ink, measured on a canvas, not its line-tall button: each word is drawn small on a canvas and traced column by column (openings inside letters closed up), and runs of columns reaching about as high and low become its boxes (the T's bar and stem, "rum", the p's tail and bowl), so smaller words tuck in under a T's bar or beside a p's tail (and lie above bigger words, so they can still be pointed at); scaled up to 2x to fill it; a word in both clouds moves and resizes to its new spot while fading out and back in, leaving words fade out, new ones fade in; keeping words at their spots let the cloud drift loose over the hours), groups words by event; clicking a word opens a card of its stories (closed by its ×, a click elsewhere, Escape, or the browser's back button: an open card is one history entry). Typing anywhere (or Ctrl/Cmd+F) opens a find box at the top: the cloud dims and words containing the text light up, the matching letters underlined; Enter opens the biggest match's card, Escape closes it, and Ctrl+F again in the box is the browser's own find. Light/dark theme toggle top-right (the system's choice until used, then remembered in `localStorage`; colors are CSS variables on `:root`); info button and panel bottom-right. Left alone a minute (`QUIET`; no mouse move, tap, scroll or key), the logo, the toggle and the info button fade out (see-through, in place, so the cloud doesn't move and keyboards and screen readers still reach them) and the pointer hides; any input brings them back (`wake()`/`rest()`). Never while a card, the info panel or the find box is open, or a control has the keyboard's focus (by Tab); going quiet clears a hover or tap highlight, and while quiet a mouse points at nothing (a click only wakes; a phone's tap acts as usual). The ring stays while the status isn't live (red: server unreachable; gray: restarting), so a wall display shows when it has stopped updating. Within each event group, words step back by their place (since 2026-11-16): each story leads with one word (a capitalised one among ties), each further word, and stories past the first four, step back (72% each, to 30% at most), which fades a word's gray toward the background (its orange stays) and shrinks it a little (to 79%); pointing at a word brings its related words back. A story's many words at the same surge used to make a wall of equal medium words; blur, shrinking alone and other shapes were tried and dropped. (The event list by signature was taken off the page on 2026-11-14 as too cramped; the API still serves `events`.) |
| `manifest.webmanifest`, `icons/` | Installable app (PWA, no service worker): the manifest, the ring logo as a theme-aware SVG favicon, and PNG app icons in light and dark (`icons/make_icons.py` redraws them; dev only, needs Pillow). The manifest uses the light icons; iPhones pick light or dark by the system theme at the time of adding. Chrome on Android colors an installed app's navigation bar from the manifest's `theme_color`, not the page, so the manifest's colors are all the dark background: its bar is dark in both themes (a light `theme_color` came back white after a reinstall). The page links it as `manifest.webmanifest?v=N`: bump N whenever the manifest changes, since phones may hold a copy cached before the server sent `no-cache`. |
| `tests/` | `unittest` suites per module (`test_cloud`, `test_poll`, `test_seen`, `test_rawlog`, `test_sources`, `test_schema`, `test_embed`, `test_metrics`, `test_early`, `test_tracker`, `test_signature`, `test_types`, `test_page`, `test_replay`, `test_offsite`, `test_preview`, `test_blocklist`, `test_analytics`). `test_sources` holds the v1 contract every fetcher must pass; `test_poll` also covers the HTTP side and the never-stop-polling invariants. `test_page` drives `index.html` in the system Chrome via Playwright (drawing, refresh keeping spots, cards and their four ways to close, phone taps, theme, the controls hiding when left alone) against a hand-built snapshot. `test_replay` runs 90 minutes of production's facts (`tests/fixtures/replay`, a raw log) through the rules and checks the top words against `tests/fixtures/replay_expected*.json`: a change to the cloud fails it; when that is intended, regenerate with `python3 tests/test_replay.py --regenerate` and look at the diff. |

### Data flow (each minute, `server.poll_once`)

1. Fetch every source that is due (every 60s; a slower one can be set in `EVERY`) in parallel, waiting at most
   `FETCH_DEADLINE` (40s): one still going counts as failed this poll. A failing source backs off (asked again after 1,
   2, 4, 8 minutes, then every `BACKOFF_MAX`, 15; longer if its `Retry-After` says so). Items failing `schema.valid()`
   are left out. Each result's v1 facts are appended to the raw log and the fact store (every attempt, failures too, goes to the store), then its
   `schema.view()` is added to the `Window` (a source whose view fails is marked failed; the others carry on). Every raw response the fetch received (failures too) goes to the hourly
   bodies log in `BODIES_DIR`, kept `BODY_DAYS` (14), so a parsing change can be replayed. Restart seeding, replays and `metrics.py` read the same facts back
   through `server.logged()`: from the fact store, or the raw log if the store can't be opened.
2. `memory.mark_stories` updates per-headline memory (`memory.story_seen`, by URL): first-seen time and running averages of pull;
   and by source and URL (`memory.story_times`) the oldest and newest publish time the source gave, and when the headline
   last came back after an hour (`BACK_AFTER`, the window's span) missing from its source's fetches. Each story goes out
   with its newest time as `ts`, plus `first` when it has an earlier one and `back` when it came back, so a card says
   "updated 20m ago · first 7h ago" or "back 12m ago · first 9h ago" (whichever happened last) instead of old news.
3. `score()` builds the cloud from the **Window**: the last hour of our own fetches. Headlines the source still
   carries count in full ("live"); dropped ones fade linearly over `WINDOW` (1h). Only live headlines can bring a
   word in (needs 2+ live stories); fading ones can only keep a word that was already showing.
4. With the embedder, headlines (title + `desc`) are clustered, the poller's `Window.tracker` turns the clusters into
   persistent events (`tracker.py`), and `cloud.build` counts a word only within events where it appears in 2+
   stories. Each story carries its event id; each event is scored (`Tracker.measure()`), and the poller saves new
   events, members and (every 5 minutes) scores after each poll.
5. `memory.mark_seen` updates per-word memory in `seen.json`: `[first_seen_ms, last_seen_ms, usual, quick, recent]` —
   exponential running averages over 6h (`USUAL_TAU`, drives size/`surge`/`rise`; `surge` is the score above it over
   `sqrt(usual + SURGE_K)`, so the same gain counts more for a word that was quiet), 15m (`QUICK_TAU`, drives
   `fresh`/vermilion) and 1h (`RECENT_TAU`, drives `recent`/gray). Words are forgotten after 7 days unseen.
6. `top_events()` picks the events behind the cloud's stories with the biggest surge (`EVENTS_SHOWN`, 10), each with its
   signature (`signature.py`) and its shades (`recent`, `fresh`, from the tracker's `rising` and `growth`, as
   words have). Every 5 minutes it also names every event of 2+ headlines (`Tracker.name()`), and the poller then
   saves the poll's event changes. The resulting snapshot `{updated, sources, stories, words, events}` is what `/api/cloud`
   returns, and is saved to `snapshot.json` for the next restart; stories carry their event id (the page doesn't list
   events for now).

### Invariants worth knowing

- **Facts vs conclusions:** fetchers return only what the source said (item schema v1); anything derived (display
  text, weights, cleaned titles) lives in `schema.view()` or later. A field joins the v1 core only once the algorithm
  needs it from two or more sources; until then it goes in `extra` under the source's own name.
- **Baselines:** the first batch on an empty memory (words or headlines) counts as old and steady, so a fresh
  start doesn't paint everything as new.
- **Rules version:** `server.rules_version()` combines `cloud.RULES_VERSION`, the tau/window settings, and the
  embedding model name. When it changes, usual levels reset and `replay()` relearns them from the last 24h of the
  fact store on startup. It includes `tracker.RULES`. Change any scoring constant → this happens automatically, except changes inside `cloud.py`
  logic, which need `RULES_VERSION` bumped by hand.
- **Restarts never blank the page:** `__main__` loads the saved cloud and starts listening first; the embedding model
  and the poller start after, in their own thread (`start_polling`). So `/api/cloud` serves the last run's cloud
  (`restored: true`) within about a second of a restart, through a rules change's replay, until the first poll replaces
  it. A saved cloud was made by the code before the deploy, so the page must keep reading that shape (open tabs
  already read the next deploy's).
- **Restarts:** before the first poll, `backfill()` adds to the fact store every raw-log fetch newer than the
  store's latest for that source (the whole log on first start; it reads from the oldest latest among sources still in
  `SOURCES`, so a retired one doesn't make it read the whole log), always in time order, so facts are never
  rewritten. Then `seed_stories()` rebuilds headline memory and the window from the store's last day, and
  `load_events()` picks up the events seen in the last 20 minutes under the same `tracker.rules()`, so ids carry on.
- **Each Window has its own Tracker:** replays and `metrics.py` follow events in memory; only the poller's is loaded
  and saved.
- **Resilience:** one failing, slow or malformed source, a disk error, a failed replay, or a model that fails to load (the cloud goes on without events) must never stop or stall the poller. The off-site copy runs
  in its own thread and retries each round; a failure there never reaches the poller.
- **Retired sources:** a source taken out of `SOURCES` goes in `server.RETIRED`; its facts stay in the store, but
  restarts, replays and `metrics.py` leave them out (`logged()`). GitHub was retired on 2026-11-14 (spam forks), Wikipedia (`wiki`) on 2026-11-16 (its page views
  are a day late; its live edits, tried instead, found too few articles to add anything).
- **Static serving** is restricted to the paths in `server.STATIC` so the `.py` files and runtime data never leak; a new served file goes there, in the Dockerfile and in `.dockerignore`.
- **Fact store** writes never block the cloud: a store that fails is reported and reopened on the next poll. Event
  changes that fail to save are kept and written with the next poll's.
- **No credentials in stored responses:** keys in URLs are blanked and secret requests skipped; test any new
  credential-bearing request the same way (`tests/test_sources.py`, `Responses`).
- Runtime data (`seen.json`, `snapshot.json`, `raw/`, `bodies/`, `snapshot.db`, `analytics.db`, `model/`) is git-ignored; in production it lives on the `/data` volume.

### Deployment

`Dockerfile` installs requirements and fetches the model at build time (runs offline with `HF_HUB_OFFLINE=1`),
then copies only the files whitelisted in `.dockerignore`. **A new top-level module must be added to both the
Dockerfile `COPY` line and `.dockerignore`.** Fly keeps the one machine always running since the poller must
never sleep. A deploy stops it before starting the new one (they share the volume), so a few seconds with no server
are unavoidable; open pages keep their cloud through them. Its health check (`/`) waits 10s after a start, since the
proxy doesn't route to a machine whose check failed until one passes (30s later).

## Conventions

- Types: items crossing module boundaries are `schema.Item` (facts) or `schema.Working` (the view); annotate new
  functions that take or return them, and keep `mypy` clean.
- Conventional-commit messages (`feat:`, `fix:`, `refactor:`, `test:`, `tune:`, `style:`, `chore:`, `docs:`),
  written in plain language describing the user-visible effect.
- Comments explain *why* in plain prose, often citing the measurement behind a constant. Keep that style
  when tuning numbers.

## Roadmap

`PLAN.md` holds the current core plan (ingest → persistent events → snapshot) and its status. Read it
before starting algorithmic or storage work, and tick off or revise it as phases land.
`EXPERIMENTS.md` holds ideas tested against the fact store before they shape the product (E1: flagging stories
before they blow up, by surprise in embedding space plus spread; E2: naming events; E3: signatures in matching; E5: what a snapshot is: wave front, consensus, focus);
record results there.

## Keeping this file current

This file is the base context for every conversation about this project. **Whenever you change something it
describes** — add, remove or rename a module or source, change the data flow, scoring, memory layout, window,
tau constants, API shape, env vars, deployment, or conventions — **update the relevant section of this file in
the same change.** Keep it a summary: describe structure and intent, not line-by-line detail, and remove
anything that is no longer true.
