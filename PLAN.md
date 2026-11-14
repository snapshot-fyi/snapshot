# Core plan: ingest → meaning → snapshot

Goal: raise the algorithm's quality by making three things explicit: how incoming data is
formatted and logged, how meaning (events) is extracted from it, and what the served snapshot
represents. Presence, filtered views and other UI features come later; they sit on top of this.

```
 sources ──► Phase 1: INGEST ──────► Phase 2: MEANING ───────► Phase 3: SNAPSHOT
             upstream bodies         persistent events         now:   top events + cloud
             Item schema v1          lineage (merge/split)     today: events by day's surge
             SQLite: polls, items,   event scores (6h/1h/15m)  event cards: title timeline
             sightings               AI titles, versioned      snapshots stored, API v2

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

One normalized shape for every source, and the ability to re-parse.

- **Item schema v1**, which every fetcher converts to:
  `source, url (ID), title, rank, value?, published_ts?, desc?, group?, extra{}`, with the
  schema version on every record.
- **Upstream responses kept:** compressed hourly files of raw response bodies, so parsing changes
  (publisher stripping, language filter, caps) can be replayed.
- **Normalized data in SQLite** on the Fly volume:
  - `polls(t, source, status, error)`
  - `items(url, source, title, desc, published_ts, first_seen, last_seen)`
  - `sightings(poll_t, url, rank, value)`, replacing a full feed rewrite every minute
- **Backfill** from the existing 30-day raw log; replay and restart seeding read from the database.

## Phase 2: meaning (persistent events)

An event becomes a real object with an identity, a history and relationships.

- **Matching across polls:** each poll's clusters match existing events by shared headline URLs,
  falling back to embedding similarity; otherwise they become a new event.
- **Lineage:** on a merge the older ID survives; on a split the largest part keeps the ID. Both
  are recorded as links (`merged`, `split`, `related`), so related events can be followed over time.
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
  comparing algorithms. Served as API v2.

## Open decisions

1. Do words keep their own scoring, or come entirely from events? (Leaning: from events.)
2. How much membership change triggers a new title?
3. Retention: 30 days of upstream bodies; normalized data forever?
4. "Today": rolling 24 hours, or since midnight (in which time zone)?

## Status

- [x] Phase 0: replay metrics — `metrics.py` (event id churn, blink-outs, top-word visibility; titles wait for
      Phase 2). Baseline below; re-run on a longer log once production has a few days of it.

### Baseline (2026-11-13, rules 3 + embeddings)

Production's log, 2026-11-13 15:19 to 2026-11-14 01:16 UTC (9.9h, 584 polls; the log only started that day):

| Metric | Value |
|---|---|
| Cloud size | 139 words, 86 events (2+ headlines) a poll |
| Event id churn | 38% of continuing events change id (1,886/h of 5,019/h), though their headlines barely change (median overlap 1.0) |
| Events born / ended | 49/h / 45/h |
| Blink-outs | 28/h back within 1h (median 6m gone), of 68 exits/h |
| Top-10 word visibility | median 188m unbroken, none under 15m; only 7 complete runs, 35 cut by the short span |
- [ ] Phase 1: schema, SQLite store, upstream bodies, backfill
- [ ] Phase 2: event matching, lineage, scoring, titles
- [ ] Phase 3: snapshot v2, Today view, event cards
