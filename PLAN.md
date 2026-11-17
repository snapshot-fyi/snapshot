# Core plan: ingest → meaning → snapshot

Goal: raise the algorithm's quality by making three things explicit: how incoming data is
formatted and logged, how meaning (events) is extracted from it, and what the served snapshot
represents. Presence, filtered views and other UI features come later; they sit on top of this.

```
 sources ──► Phase 1: INGEST ──────► Phase 2: MEANING ───────► Phase 3: SNAPSHOT
             upstream bodies         persistent events         now:   top events + cloud
             Item schema v1          lineage (merge/split)     today: events by day's surge
             SQLite facts: items,    event scores (6h/1h/15m)  event cards: title timeline
             fetches                 AI titles, versioned      snapshots stored, API v2

 Phase 0: MEASURE ── replay the stored log and report metrics after every change ──────────►
```

The key gap today: `embed.events()` reclusters every poll and numbers events from 0, so an event
has no identity from one minute to the next. Words and headlines have memory; stories don't.

## Phase 0: measurement (do first, alongside Phase 1)

A replay tool that runs the stored log through the pipeline and prints metrics, so every change
is judged against real data:

- **Event stability:** event-ID churn per hour for what is really the same story.
- **Blink-outs:** words that vanish and return within the hour.
- **Visibility:** how long the top stories stay visible.
- **Title churn:** once titles exist.

## Phase 1: ingest and storage

### Principle: keep what we saw apart from what we concluded

```
 RAW          exact upstream responses                        14 days    re-parse a source differently
 FACTS        what each poll returned, never edited           forever    items, fetches
 CONCLUSIONS  what an algorithm made of the facts             rebuild    events, scores, titles, canonical URLs
 VIEWS        what the page (and one day an API) serves       stored     snapshots
```

- Facts are only ever appended. A wrong number is a bug in a conclusion, never in the record.
- Every conclusion is tagged with the rules version that produced it, so it can be dropped and rebuilt, and two
  algorithms can be run side by side over the same months of facts (the main reason to keep facts forever).
- Every row carries its time (UTC unix seconds), so "what did we know at T" has one answer.
- Anything a later algorithm might do differently (URL canonicalisation, language filters, publisher stripping)
  is a conclusion, not baked into the facts.

### Database: SQLite

One file on the Fly volume, stdlib `sqlite3`, WAL mode, the poller as its only writer. It fits a single always-on
machine, needs no extra service, and the whole history is one file to copy down for local replays. Heavy analysis
over months can read that file with DuckDB without migrating anything. Postgres only earns its keep with several
machines writing or a public API under real load; the facts layout moves over unchanged if that day comes.
Backups are new work: today the volume is the only copy (see open decisions).

### Item schema v1: one observation of news

At time *t*, source *s* showed text *x*, pointing to thing *u*, at position *r*, perhaps with a count *v*.

| | Field | Stored on | Why it is in the core |
|---|---|---|---|
| always | `url` | item | identity: "the same thing again" |
| always | `title` | item | meaning: the words a reader sees, exactly as the source gave them |
| always | position | fetch | attention as an order: every list has one |
| optional | `value` | fetch | attention as a count, in the source's own unit |
| optional | `about` | item | more meaning: the source's own extra words |
| optional | `since` | item | when it was published or started trending |
| catch-all | `extra` | item | everything else the source sent, raw |

- **Units cancel.** Scoring uses a count only as a share of the biggest count in the same list, and position when
  there is none, so a new source with an unfamiliar metric needs no special handling.
- **Promotion rule.** A field joins the core only once the algorithm needs it from two or more sources; until then
  it lives in `extra`, where source-specific scoring rules may read it. So `by` (publisher, channel) and Google
  Trends' `group` start in `extra`.
- **No conclusions in facts.** Today's fetchers mix some in; v1 moves them to scoring: display `meta` is rebuilt
  from `value` and `extra`, Trends headlines store real searches (the ×0.6 moves to scoring), YouTube titles keep
  their "(Official Video)", and Trends' `desc` (its headlines joined) is built at scoring time.
- **A new source** is one function returning an ordered list of `{url, title}`, plus `value`/`about`/`since` when
  it has them and the rest in `extra`.

### Facts tables

- `items(id, source, url, title, about, since, extra, first_seen)`: what a source said about a
  headline, stored once. If a source rewords a headline, that is a new item with the same URL, so a replay sees
  exactly the text each poll had.
- `fetches(id, t, source, status, error, items, same_as)`: one row per source per poll, failures included. `items`
  is the ordered list the source returned, `[[item id, value], ...]`, so rank is position and counts are
  kept every minute, as the scorer uses them. A list identical to the source's previous fetch (43% of them) stores
  `same_as` that fetch instead.
- Measured by loading production's first 10 hours into the store: 7.2MB a day, 2.6GB a year (estimated 4.3MB
  before building it). Fetch lists are about half; the rest is items, since a URL averages four versions a day,
  mostly Google News, whose other-publishers list and publish times keep moving. With the raw log and 14 days of
  bodies beside it, the 1GB volume lasts about 3 months: grow it, or archive finished months, before then.

### Steps

1. **Item schema v1**: every fetcher returns the shape above, with the schema version recorded; scoring and the
   page take over the conclusions the fetchers used to make. Cloud output must not change (check with
   `metrics.py`), except where a conclusion moving is the point.
2. **Store**: `store.py` creates and writes the tables; the poller writes each fetch as it lands. The raw log keeps
   being written alongside until step 4 checks out.
3. **Backfill** the database from the raw log.
4. **Read from the database**: replay, restart seeding and `metrics.py`. Acceptance: `metrics.py` over the database
   reports exactly the baseline it reports over the raw log.
5. **Upstream bodies**: compressed hourly files of each response, kept 14 days.

## Phase 2: meaning (persistent events)

An event becomes a real object with an identity, a history and relationships.

- **Matching across polls:** each poll's clusters match existing events by shared headline URLs,
  falling back to embedding similarity; otherwise they become a new event.
- **Lineage:** on a merge the older ID survives; on a split the largest part keeps the ID. Both
  are recorded as links (`merged`, `split`, `related`), so related events can be followed over time.

### What E1 already learned about matching (see `EXPERIMENTS.md`; working code in `early.Tracker`)

E1 needed events with an identity before Phase 2, so `early.py` built one offline and tested it on production's
first 14 hours. Start from it rather than from scratch:

- **Events own headlines, by URL.** A headline stays with the event that first took it for as long as that event
  lives. Clusters still regroup every poll, but that no longer moves headlines between events, so a cluster that
  splits or merges never makes an old story look new. This mostly replaces the merge/split rules above: events
  rarely need to merge, because clusters do the merging and ownership absorbs it.
- **A new headline joins the event owning most of its cluster only if it's at least 0.4 alike** (cosine to that
  event's centroid). Typical joins sit at 0.57 and most below 0.4 were strays; that bar dropped the strays from the
  FAA event (Van Hollen, "fox", JetBlue). Don't raise it: at 0.55, 16% of true same-event joins get refused, and
  each one becomes a false new event.
- **Two or more far headlines in one cluster fork a new event, linked to its parent.** That's the `related` link
  above. A single far headline waits unowned until a second arrives.
- **An event ends 5 minutes after it was last seen and lets go of its headlines.** That was enough for E1. A
  persistent event probably wants a longer grace period, so a story that dips out of the window isn't reborn.
- **Embed Google Trends items by their headlines, not their search term** (`early.event_text()`). A search term
  names a topic ("ground stop"), not an event.
- **Keep potion.** Bigger and instruction-tuned models (bge-small, Qwen3-Embedding-0.6B) gain at most +0.02 AUC on
  hand-labelled joins, at 100–1,000x the compute.
- **Known limit: two events of the same kind merge.** The nationwide FAA ground stop joined a regional NYC ground
  stop (0.70 alike). No similarity bar splits them, and neither does a bigger model. If that matters, it needs
  places and scale ("nationwide" vs "NYC"), or a jump in an event's rate of new headlines.
- **Store each event's rate of new headlines in `event_scores`.** A *jump* (3+ new headlines in 15 minutes, at 3x
  the event's previous rate) was E1's best early signal: 56% of jumps blew up, against 22% at random. But it's
  unproven on held-out hours, so record the rate now and decide later whether it drives anything.
- **Event scoring:** the pull and running-average machinery words already use (6h, 1h, 15m),
  stored as a time series per event.
- **Titles:** an LLM runs only when an event is new or its headlines changed substantially.
  Rules: consensus facts only (stated by 2+ independent headlines), 8 words or fewer, plus a
  2–3 word label. Every version is stored, giving each event a title history.
- **Tables:** `events`, `event_members(event, url, joined_t)`, `event_links`, `event_scores`,
  `event_titles`.

## Phase 3: what the snapshot represents

- **Now:** top events by surge (the "top 5"), plus the word cloud scored within those events.
- **Today:** events ranked by total surge over the day, so the morning's big story stays reachable
  without slowing down the live cloud.
- **Event card:** title timeline, headline count over time, related events.
- **Stored snapshots:** every snapshot (or one every N minutes) saved, for looking back and for
  comparing algorithms. Served as API v2. (Now step 1 of the next section.)

## Next: scrubbing through time and notifications (planned 2026-11-15, nothing built)

Both share one piece: a notification points at a moment, and the scrubber is where tapping it lands. So history first.

**Order**
1. **Snapshot history.** Save every published snapshot (85KB JSON, 25KB gzipped today; slimmed to what the page
   reads, likely under 10MB/day) in a `snapshots(t, blob)` table in the fact store's file. Keep 7 days at full
   resolution, then one every 15 minutes. Storing beats recomputing from facts: it shows what people actually saw,
   even after the rules change. Start early: every day not saved can't be scrubbed back to.
2. **Spike detector in shadow mode.** Logs would-be notifications, and is replayed over the fact store to count how
   often it fires. First rule to try: one event on **4+ platforms** entering the **top 3 by surge**, not notified about in the
   last 6h. E1 found early "jump" signals noisy (the cloud itself was ahead on the ground stop), so the rule leans on
   breadth. Target: some days none or one, busy days a few. Tune on a week of logs before any push goes out.
3. **Scrubber.** `/api/cloud?at=<ms>` (nearest saved snapshot) and `/api/timeline` (one activity number a minute,
   plus spike markers). A bar along the bottom: activity sparkline, spike dots, drag handle, play, and **Live**.
   The keep-in-place layout and fade make dragging read as a time-lapse. Auto-refresh pauses while scrubbed back.
4. **Push notifications, for anyone who installs the app.** Web Push: a small service worker (push and
   notification clicks only, **no caching**, or stale pages come back), VAPID keys, `pywebpush` on the server,
   subscriptions in SQLite. Opt-in from a 🔔 button (iPhone needs a tap, and only the home-screen app, iOS 16.4+, can
   get pushes). Each subscription keeps its time zone for quiet hours. Maybe a badge on the app icon too.
   - **Looks like:** the event's signature as the title ("FAA × ground stop × flights"), "On 5 platforms · 23 stories in
     30 min" as the body, and on Android a small rendered cloud as the image (Pillow on the server; iPhone shows
     text only; a first version can skip the image). Tapping it opens the cloud at that moment with that word's card open.
   - Ruled out: periodic background sync (Chrome only, vague timing, can't react to a spike).

**What to save (thought through 2026-11-15, on hold).** Everything can be rebuilt from the fact store, so saved
snapshots are a cache tagged with the rules version, not a new truth. But one moment can't be rebuilt alone: a word's
size needs its 6h usual level, so 2:14pm means replaying ~24h of polls up to it (the 90-minute fixture takes ~1.7s on
a laptop; a day would be minutes on Fly's one shared CPU). Fine as a background job, far too slow for a scrubber; a
rebuild also shows today's rules and different event ids, not what was shown.
- Save one **frame** per minute: `updated`, rules version, each word's key, label, surge, recent, fresh, sources, and
  its stories as fact-store item ids with their pull, plus those stories' shades. Titles and URLs are already in
  `items` (stories are 56KB of today's 85KB snapshot), so a frame is ~2KB gzipped: ~3MB/day, ~1GB/year. Every minute
  for 30 days, then one per 15 minutes.
- `/api/cloud?at=` rebuilds the full snapshot from the frame plus `items`, so the page reads it as today.
- Event scores are already saved every 5 minutes (`event_scores`), so an event-based day view needs nothing new.

**A day view (on hold).** Three shapes, maybe together:
1. **Ribbon:** the day's activity as a sparkline, each spike labelled with its event; tapping scrubs there. It doubles
   as the scrubber's bar, so day view and scrubbing become one screen.
2. **Day cloud:** words sized by attention over the whole day, shaded by when they peaked.
3. **Top stories of the day:** events ranked by total surge (Phase 3's "Today"), with peak time and platforms.

**Still to decide:** which day view (leaning: ribbon first, day cloud later); a day as the viewer's midnight to
midnight or a rolling 24h (frames make either cheap); the quiet hours by default; whether people can choose how many notifications they get (a single
"big stories only" setting to start); where history older than 7 days thins to.

## Launch, analytics and durable storage (planned 2026-11-15, nothing built)

**Before posting anywhere**
- [x] **Link previews** (2026-11-15: `preview.py`, `/og.png`, the live cloud as a picture). Before, the page had no `og:` tags, so shared links showed bare. Add `og:title`/`og:description` and an
  `og:image`, ideally a picture of the live cloud (rendered on the server, refreshed every few minutes).
- **Load:** every open tab checks every 10s, so 1,000 visitors from an HN front page is ~100 requests/s on one
  shared CPU and a stdlib `ThreadingHTTPServer`. Mostly 204s, probably fine, but load-test it first, and slow the
  check for a tab nobody has touched in a while.
  - 2026-11-15, `loadtest.py` on a local server held to 1 CPU and 512MB: **6,000 viewers (~600 requests/s), no errors**,
    checks p99 under 10ms, new-cloud fetches p99 ~100ms, 115MB of memory, polls unaffected. The one weak spot, 1% of
    new-cloud fetches stalling a full second, was the stdlib's backlog of 5 connections: raised to 512. The 204 checks
    are no longer logged.
  - Production, same day: **1,000 viewers (~100 requests/s) for 3 minutes, no errors.** Checks p50 70ms / p99 ~110ms,
    new clouds p99 ~200ms (most of it the round trip from the test machine); two short blips to ~1.2s p95 and ~450ms,
    likely the minute's poll on the shared CPU. The machine averaged ~12% CPU since boot, test included, with no
    noticeable steal (no throttling). Comfortable for a launch; if a front page brings far more, the next steps are a
    bigger CPU (`performance-1x`) or a slower check for idle tabs.
- [x] **Deploys keep the cloud** (2026-11-17): each poll's cloud is saved to `snapshot.json`, and a restart serves it
  ("Restarting" on the page) from about a second after starting until its own first poll. Before, a deploy showed no
  cloud for ~12s (SIGINT 12:41:47, first poll 12:41:59), and a rules change for that plus the replay: 16s on one laptop
  core for production's 23h log (over half of it `tracker._revive`, a fifth the blocklist, now remembered: 13.5s), so
  a minute or more on Fly, where a normal restart's steps ran 3-5x slower than here. Locally after: a cloud at 0.55s
  either way (was 3.2s and 19s), the fresh one at 3.2s and 16s. Left: the few seconds Fly has no machine up.
- [x] **Analytics** (2026-11-15, `analytics.py`, `/stats`), so launch traffic and its referrers are counted. Not yet in the
  off-site copy (`analytics.db` lives only on the volume).
- [x] **Unconfigured sources off the page** (2026-11-15): Reddit and X showed "Needs setup" with our setting names.
  Reddit closed self-service API access in Nov 2025 and stopped taking new requests on 2026-10-31 (third-party
  reports; its RSS and .json feeds also answer 403); X's API is paid. Both fetchers stay, ready for keys.
- [x] **Blocklist** (`blocklist.py`): slurs, crude words and porn sites never shown; a headline with one is left out
  entirely, so it can't appear in a card either (2 of 2,731 headlines over two days).
- [x] **Lemmy** (2026-11-15): lemmy.world's hot list across all communities, memes included (the internet in
  general, as Sam put it), NSFW-flagged posts left out; cross-posts of one link are one story. Compare `metrics.py`
  for the day before and after it went live: there is no Lemmy history to replay.
- [x] **Twitch** (2026-11-15): the top 100 English live streams (`helix/streams`, app access token from a client id and
  secret, never recorded). Facts keep the stream title, game and streamer; `view()` scores and shows
  "Game · Streamer" only (the titles are noise), so a game many streams carry becomes a word and a streamer's name
  only when other sources pick it up. **Changed the same day:** game names crowded the cloud (11 words from Twitch
  alone, "Chatting" at #5), since 7 streams of one game counted as 7 stories. Now `view()` reads Twitch one game at a
  time: one item per game (all its viewers, a link to its page, its top streamers on the card), one story, so a game
  needs another source to enter the cloud and Twitch only confirms it (on a saved poll: 98 streams, 47 games, 0
  words from Twitch alone). First fetch: Just Chatting 16 of 100 streams, Minecraft 8, WoW 7; a constant
  category like Just Chatting should settle small once its usual level is learned. Watch it for a day.
- [ ] **A `Source` object per source** (proposed): id, name, `fetch()` and `read(item) -> Working` together, in place
  of the `if sid ==` branches in `schema.view()`/`_title()`/`_meta()`. Scoring stays shared. No behaviour change.

**Where to post:** Show HN (HN is one of the sources); r/InternetIsBeautiful; a "how it works" write-up (nine sources,
event embeddings, scoring against each word's own history) for HN/Lobsters; Bluesky and Mastodon with a screenshot
during a big breaking story; r/dataisbeautiful with a time-lapse of a news day (needs the scrubber); newsletters
(Garbage Day, Waxy, Kottke, Data Is Plural, FlowingData, Sidebar, Nieman Lab); Product Hunt and r/SideProject.
Best hook: post while a big story is breaking, with a clip of it taking over the cloud.

**Analytics: our own, no cookies, no banner.** Count in SQLite: page loads of `/` (not the 10s checks), referrers,
daily unique visitors as a hash of IP + user agent with a salt that changes daily (never stored raw), and a small
`/api/hit` for events: card opens, clicks out to a story (by source), installs (`appinstalled`) and installed vs
browser (`display-mode: standalone`). "Watching now" falls out of the 10s checks. Fallback if we don't want to draw
a dashboard: GoatCounter (free, one script tag). Ruled out: Google Analytics (needs a consent banner in the EU),
PostHog (more than we need).

**Durable storage.** Today everything lives on one 1GB Fly volume in `iad` (50MB used on 2026-11-15): one disk on
one host, with Fly's daily snapshots kept 5 days (172MB stored). That covers a bad write, not losing the volume,
the host or the account. Growth measured over the first 3 days: fact store ~7MB/day (~2.5GB/year), raw log
~2MB/day (kept 30 days), bodies ~12MB/day (kept 14 days, ~170MB steady); per-minute frames would add ~3MB/day. **The 1GB volume
fills around March 2027** even without frames: grow it (Fly volumes are about $0.15/GB-month, so 5GB is ~$0.75).
- **Plan:** an off-Fly copy in S3-compatible object storage.
  1. Upload each finished hourly raw-log file (append-only, never rewritten, ~0.75GB/year) and keep it forever. The
     facts can then always be rebuilt: startup's `backfill()` already rebuilds the fact store from a raw log.
  2. Copy the database nightly (`VACUUM INTO`, gzipped): keep the last 7 nightly copies and one a month.
  - Optional later: Litestream, for a continuous copy, restorable to within seconds. More moving parts (a second
    process in the container), so not to start with.
- **Where (approximate prices, check before choosing):** Cloudflare R2 (~$0.015/GB-month, 10GB free, no egress fees),
  Backblaze B2 (~$0.006/GB-month, 10GB free), Tigris on Fly (~$0.02/GB-month, a free tier, and `fly storage create`
  sets the app's secrets itself), AWS S3 (~$0.023). At ~4GB in the first year, any of them is free or under $1 a
  month. Leaning: R2 or B2, so the backup isn't with the same provider as the app.
- **Chosen: Cloudflare R2** (2026-11-15). Steps 1 and 2 built in `offsite.py`; on once Sam sets the `R2_*` secrets.
- The storage keys are Fly secrets, set by Sam; uploads must keep the no-credentials-in-stored-responses rule.

## Open decisions

1. Do words keep their own scoring, or come entirely from events? (Leaning: from events.)
2. How much membership change triggers a new title?
3. Retention: event scores add 2.4MB a day (every 5 minutes; `tracker.SCORE_EVERY`). Upstream bodies 14 days (measured ~30MB/day, ~420MB of the 904MB free; Reddit and X would add
   about half again), facts forever (~2.6GB a year), conclusions rebuildable.
4. "Today": rolling 24 hours, or since midnight (in which time zone)?
5. Backups for the database (proposal in "Launch, analytics and durable storage" above): where to (Fly's Tigris object storage, or elsewhere) and how often (a nightly
   `VACUUM INTO` copy is simplest; Litestream streams every change).

## Loose ends (outside the core plan)

- **Installed app's navigation bar on Android** (left as is on 2026-11-14): Chrome paints it from the manifest's
  `theme_color` / `color_scheme_dark`, by the phone's system theme, not the page's toggle. It comes out a slightly
  different shade from the page's dark background (#151516), probably Android adjusting it for contrast; a screenshot
  of the bar in each mode would give the exact color to match. In light mode a faint gray line showed above it.
  On 2026-11-15 a reinstall brought the white bar back (a fresh install seemed to read the light `theme_color`, not
  `color_scheme_dark`), so the manifest's base colors are now dark too: the bar is dark in both modes, as accepted. It
  stayed white until the page linked the manifest as `?v=2` (the phone held a cached copy); confirmed dark after.
- **Cleanup and tests** (2026-11-15; CI left out for now):
  - [x] Page tests (`tests/test_page.py`, Playwright on the system Chrome): drawing, refresh, cards, phone taps, theme.
  - [x] Fixed-replay test (`tests/test_replay.py`): 90 minutes of real facts under `tests/fixtures/`, top words checked
        against a stored result, with and without embeddings.
  - [x] Word and headline memory out of `server.py` into `memory.py`; types on the server's untyped functions
        (the fixed replay's output unchanged).
  - [x] Experiment switches (`?motion`, `?layout`) off the page (fade and keep-in-place stay); `experiments/` checked
        and indexed in EXPERIMENTS.md, nothing deleted (every output is cited or another script's input).
- **Focus on the logo ring** (pocketed 2026-11-15): E5 found one number a minute for how concentrated attention is,
  the effective number of wide stories (16-45; lowest on the ground-stop night). The ring's pulse could show it:
  stronger when one story has everyone, softer when attention is scattered. No new word rules; see EXPERIMENTS.md E5.
- [x] **Stories that come back** (pocketed 2026-11-17, done the same day): a card now says "back 12m ago · first 9h
  ago" or "updated 20m ago · first 7h ago", whichever happened last (`memory.story_times`); on production's 21h, 15%
  of card lines read back and 6% updated, and the 3% whose age flipped with Google News's old and new times hold the
  newest. Rewording needed nothing: the window already keeps each URL's newest wording. Original note:
  a headline returns to the trending lists, but its card still shows
  the time it was first published, so it reads as old news. Two things happen, both seen in production's 13-14 Nov
  log: a source leaves a headline for 2h+ and brings it back unchanged (24 Google News headlines, 20 Bluesky trends in
  23h), and Google News moves an article's publish time on the same URL as the outlet updates it (30 articles; one ten
  times over 4h). The facts already hold both: every fetch is stored, and a moved publish time is a new item. The card
  could say "back 12m ago · first 9h ago" for a headline that returns after an absence (from `memory.story_seen`'s
  first and last sightings, plus when it came back), and show a source's newer publish time where it gave one (check
  first which time the card takes when an item's `since` moves). A reworded headline under the same URL is a new item
  too, so the card could show the newest wording with its time.
- **Display mode** (done 2026-11-17): for a screen left showing the cloud. After a minute with no input the logo, the
  info button and the theme toggle fade out, and the mouse pointer hides; any mouse move, tap, scroll or key brings them
  back until the next quiet spell. Never while a card, the info panel or the find box is open, or a control has the
  keyboard's focus. Decided: always on, no `?display`; while hidden the ring alone stays when the status isn't live
  (red: server unreachable; gray: restarting). Result: the cloud doesn't move as they hide (1920x1080 and 390x844,
  light and dark), and a mouse left on the cloud no longer lights the words that new clouds slide under it.

## Status

- [x] Phase 0: replay metrics — `metrics.py` (event id churn, blink-outs, top-word visibility; titles wait for
      Phase 2). Baseline below; re-run on a longer log once production has a few days of it.
- [x] Phase 1: schema v1, SQLite facts store, backfill, read from the database, upstream bodies
  - [x] Step 1, item schema v1 (`schema.py`). Checked on production's log: every one of 173,149 old items reads
        back as the scorer saw it except two fields from older fetchers (HN meta with an age, 15:19-16:10; Trends
        headlines with no desc, 15:19-21:51), and on the span after that `metrics.py` gives identical numbers
        before and after. The baseline below is re-run with today's rules applied to the whole log.
  - [x] Step 2, fact store (`store.py`): the poller records every fetch, failures included, next to the raw
        log. Production's 10 hours (4,010 fetches) read back from it exactly; 42% of fetches are `same_as`.
  - [x] Step 3, backfill (`server.backfill()`): at startup, every raw-log fetch newer than the store's latest for
        its source, oldest first, so a first deploy takes the whole log and a crash or a store outage is filled
        in on the next start. Production's log backfills in 0.9s and reads back exactly. Not recoverable: failed
        fetches from before the store (the raw log never had them), and a store outage in the middle of what it
        already has (only the tail is filled).
  - [x] Step 4, read from the store: restart seeding, replays and `metrics.py` read the fact store through
        `server.logged()`, the raw log only when the store can't be opened. Acceptance met: over production's
        first 12 hours (714 polls, backfilled and live rows alike) `metrics.py` on the store and on the raw log
        give identical output. The raw log is still written: until database backups exist it is the second copy
        of every fact, and it feeds the backfill.
  - [x] Step 5, upstream bodies: every raw response each fetch receives, failures included, in hourly xz files in
        `BODIES_DIR`, kept 14 days. Keys in URLs are blanked and Reddit's token request is never recorded. A live
        poll: 7 sources, 68 responses, 691KB plain, 116KB compressed for the first fetch of an hour.
- [x] Phase 2: event matching, lineage, scoring, titles
  - [x] Step 1, persistent events (`tracker.py`): E1's matching moved into the server. Events own headlines by URL,
        join at 0.4, fork with a parent, and end 5 minutes after their last headline leaves the window (so a story
        that drops out of a feed for under an hour keeps its id). Stored as `events` and `event_members` in the
        store's file, tagged with the rules, and picked up again on restart. The cloud now counts words within these
        events. Production's 24 hours to 2026-11-14 10:38 UTC (1,425 polls), clusters vs persistent events:

        | Metric | Clusters | Persistent events |
        |---|---|---|
        | Event id churn | 32.7% | **0%** |
        | Events born / ended | 903 / 911 | 668 / 674 (-26%) |
        | Blink-outs back within 1h | 642 | 551 (-14%) |
        | Cloud size | 137 words, 84 events | 138 words, 84 events |

        Not done: a story back after its event ended is a new event (no revival yet); same-kind events still merge
        (the FAA case); no merge links, since ownership makes merges rare.
  - [x] Step 2, event scoring (`Tracker.measure()`): every poll, an event's pull is its headlines' summed pull in the
        window, followed by the word memory's three running averages (6h, 1h, 15m), with surge against the 6h level
        (events born on a fresh start are the baseline; later ones start from nothing). Also its headlines, sources,
        new headlines in the last 15 minutes, and E1's jump. Stored in `event_scores` every 5 minutes (2.4MB a day),
        and picked up again on restart. Recorded only: the page doesn't use it yet. Replaying production's 24 hours to
        2026-11-14 15:40 UTC: 541 events, 90 jumps (the FAA ground stop's at 21:15, as in E1); the FAA event led by
        surge from 22:00 to 02:00. Most of the top 5 by surge are single-source Google Trends searches ("bryce
        james", "mega millions"), since a trend's pull is high and it arrives all at once: worth weighing sources
        when events start driving the page (open decision 1).
  - [x] Step 3, naming events. Tested in E2 (`EXPERIMENTS.md`): LLM titles are readable (Haiku nearly matches Opus
        at a fortieth of the price) but small local models invent facts. Leaning instead toward a free *signature*:
        the few words 2+ headlines share that set the event apart ("Jake Bauers · Brewers · Red Sox · deal"), which
        also matched same-kind events better than embeddings (0.93 vs 0.89 AUC). An LLM title can come later as a
        "read more" line.
        - [x] Signatures on the page (`signature.py`): the top 10 events by surge listed by signature, linked both ways
              with the cloud. Tried beside the cloud, then as one scrolling line at the top; taken off the page again on
              2026-11-14 as too cramped, to revisit (the API still serves `events`, and their signatures are stored).
        - [x] Signatures over time and in matching (E3, `EXPERIMENTS.md`). Each event's signature is stored in
              `event_signatures` whenever it changes (checked every 5 minutes): a free history. A headline now joins
              an event only if its signature agrees too (`SIG_JOIN` 0.1), and new headlines that match an event
              ended in the last 24 hours by both signature (0.4) and embedding (0.7) bring it back with its id.
              Production's 24 hours to 2026-11-14 21:35 UTC, before and after:

              | Metric | Embedding only | + signatures |
              |---|---|---|
              | Same-kind headlines joining (E1's labelled tests) | 54% | 24-33% |
              | Same-event headlines refused | 6% | 6% |
              | Blink-outs back within 1h | 586 | **384** (-34%) |
              | Events born | 688 | 774 (same-kind stories now split off) |
              | Revivals | none | 44 in 24h, none wrong of those labelled |
              | Cloud size | 135 words, 83 events | 131 words, 87 events |

              After a restart only events that end from then on can come back (headline texts aren't stored).
- [ ] Phase 3: snapshot v2, Today view, event cards

### Baseline (2026-11-13, rules 3 + embeddings, item schema v1)

Production's log, 2026-11-13 15:19 to 2026-11-14 01:16 UTC (9.9h, 584 polls; the log only started that day):

| Metric | Value |
|---|---|
| Cloud size | 138 words, 86 events (2+ headlines) a poll |
| Event id churn | 37% of continuing events change id (1,846/h of 5,005/h), though their headlines barely change (median overlap 1.0) |
| Events born / ended | 48/h / 44/h |
| Blink-outs | 28/h back within 1h (median 5m gone), of 68 exits/h |
| Top-10 word visibility | median 324m unbroken, none under 15m; only 5 complete runs, 35 cut by the short span (too few to trust) |
