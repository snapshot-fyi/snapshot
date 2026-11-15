# Experiments

Ideas tested against the fact store before they shape the product. Each states a hypothesis, how it is measured,
what it must beat, and what would make us drop it. Results go under each experiment as they come in.

## The scripts (`experiments/`, as of 2026-11-15)

All dev only, never deployed. Each is kept: the scripts reproduce a result below, and the data files are the evidence
(hand labels, paid model outputs) or another script's input. Checked against today's code on 2026-11-15: every
name they use from the app still exists; e5_record.py was run on a short stretch.

| Script | For | Runs on | Needs |
|---|---|---|---|
| `e1_join_pairs.py` | E1: dump the tracker's join tests | a raw log | the model |
| `e1_embed_compare.py` | E1: other embedding models on the labelled joins | `e1_join_pairs.jsonl`, `e1_join_labels.json` | sentence-transformers, downloads models |
| `titles_cases.py` | E2: pick events to title | a fact store | the model |
| `titles_bakeoff.py` | E2: title them several ways, grade | `titles_cases.json` | API keys for paid methods (`--dry-run` prices it) |
| `titles_phrases.py` | E2: free phrase titles | `titles_cases.json` | nothing extra |
| `signatures.py` | E2: event signatures | `titles_events_all.json`, `titles_out/` | nothing extra |
| `e3_matching.py` | E3: signatures in joining and reviving | the E1 labels, a fact store (`--db`) | the model |
| `e5_record.py` | E5: record a replay once | a fact store (`--db`) | the model |
| `e5_snapshot.py` | E5: the parts, in seconds | `e5_record.py`'s recording (some hours of it: a few minutes is too short for its averages) | nothing extra |

Outputs (`*.md`, `*.json` beside them, `titles_out/`, `e5_results.txt`) are what the results below cite; rerunning a
script overwrites its own.

## E1: Early detection ("about to blow up")

### The heart of it

> **News is what the world's attention does that we didn't predict.** Flag the surprising things that are
> starting to spread, before they are big.

### How we got here

The idea grew out of seeing Snapshot as a network of biological neurons rather than a pile of rules:

1. **Layers of units.** Headlines group into events, and events could link into stories: a network that goes
   from words to meaning to narrative.
2. **We already have neurons.** Each word's three running averages (6h, 1h, 15m) are leaky integrators, the
   textbook model of a neuron with different time constants. And the cloud works by *habituation*: a word is big
   only when it is above its own usual level, so steady input ("Trump", every day) fades, as a constant hum does.
3. **Fire together, wire together.** Headlines that share words and meaning bind into an event. The same rule one
   layer up would link events into stories: events that keep sharing people, places or headlines strengthen a
   link, and unused links decay.
4. **Predict embeddings, not text.** Instead of predicting what headlines will say, predict *where in embedding
   space* the next events will land, and measure surprise as how far real events land from that. This is
   predictive coding, a leading theory of the brain (it predicts its input and passes up mostly the error), and
   it matches the JEPA idea in machine learning (predict in representation space, not raw data). Our surge is
   already a crude version: it predicts each word stays at its usual level. Predicting in meaning-space means
   "flights grounded" isn't surprising once "FAA ground stop" was expected, while a genuinely new topic is.
5. **Turn it toward the future.** Surprise alone isn't importance: a bizarre local story is surprising and
   minor. The brain gates prediction error by *salience*; for us that is attention, spread and acceleration. A
   brand-new event that is surprising *and* already jumping between sources is likely early in its rise, so
   rank it high: catch stories earlier in their cycle of popularity than any trending list.
6. **Let it grade itself.** Every flag is a prediction that can be checked a few hours later, so the system can
   keep its own track record, which is how a claim like "about to blow up" earns trust.

One principle carried through: keep it a *transparent* network. Every flag should trace back to the headlines
and numbers behind it, with only a few settings, tuned by replaying the archive rather than learned out of sight.
In those terms the fact store is the training data, `metrics.py`-style replays are the loss, and the rules
version is the model's weights version.

### Idea

Treat news as prediction error: keep an expectation of what the world is paying attention to, and notice events
that land far from it. A surprising event alone often stays a curiosity, so pair surprise with early signs of
spread and acceleration, and flag events *before* they reach the top of the cloud.

**Hypothesis.** A new event that is surprising, spreading and accelerating goes on to reach the top of the cloud
far more often than chance, and can be flagged well before it gets there.

```
 event born ──15m──30m──60m───────────────► top of cloud (or not)
            ▲ score it here, using only        ▲ label: did it blow up?
              what was known at that moment      measure lead time
```

### Definitions

- **Event track.** Tracks own headlines by URL, so a cluster that grows, splits or merges never makes an old story
  look newly born. A new headline joins the track owning most of its cluster only if it is at least 0.4 alike to
  that track's headlines; two or more that aren't are born as a fork. Runs offline before Phase 2's persistent
  events exist; Phase 2 replaces it later. (First version matched clusters by headline overlap; see Results.)
- **Blew up (label).** Within 6 hours *after the moment scored*, one of the event's words enters the cloud's top 10
  having been absent for the whole hour before, *or* 2 more sources carry it than did at that moment. The second
  test keeps the label from depending only on our own scoring. (The first version, "reaches the top 10 or 4+
  sources", could be gamed: see Results.)
- **Scoring moments.** Each event at 15, 30 and 60 minutes old, using only data up to that moment.

### Signals at scoring time

| Signal | Measure |
|---|---|
| Surprise | Distance from the event's embedding to its nearest neighbour among the last 6 hours of events, weighted by attention (rung 1: no training) |
| Spread | Number of distinct sources; minutes until a second source carries it |
| Acceleration | Slope of its pull over the last 15 minutes |
| Path | Which source carried it first |
| Size | Its current pull, as a control |

### Baselines it must beat

- **B0** random flags
- **B1** today's surge ranking
- **B2** spread alone
- **B3** acceleration alone
- **Candidate** all signals in one readable formula (a product, or a small logistic regression)

### Metrics

- **Precision at 5 flags an hour:** of our flags, how many blew up
- **Recall:** of the blow-ups, how many we flagged
- **Median lead time:** how much earlier than the main cloud's top 10
- **False alarms per hour**
- **Strict time split:** fit on earlier weeks, test on a later held-out week; never use future data

### Steps

1. [x] **Harness:** `early.py` replays the fact store, tracks events, labels them and computes the signals, reusing
       `metrics.py`'s replay.
2. [x] **Sanity case:** the FAA nationwide ground stop in production's first 10 hours (2026-11-13). Plot each
       signal over time; does it light up early?
3. [ ] **Base rates:** blow-ups per day, and so how much data the test needs (likely 2+ weeks for 30-50
       positives).
4. [ ] **Evaluation:** candidate against the baselines on a held-out week. Go or no-go.
5. [ ] **Shadow mode:** flag live, store each flag as a prediction (a conclusion, tagged with its rules version),
       graded automatically after 6 hours. Nothing on the page yet.
6. [ ] **Rising lane:** only if the shadow track record holds up; show flags with their confidence and record.

### Needs

Has: production's raw log (since 2026-11-13 15:00 UTC, kept 30 days), embeddings, `metrics.py`'s replay, and the
fact store (`store.py`), live in production since 2026-11-14 at `/data/snapshot.db` and backfilled from the whole
raw log, so it holds the same history plus every failed fetch since. Until Phase 1 step 4 switches replays to the
store, the raw log is still what `metrics.py` and `server.logged()` read. Missing: weeks of data.
Steps 1-2 can run now; 3-4 wait for the archive.

### Getting started (for a fresh session)

- **Scope now:** steps 1-2 only: `early.py` plus tests in `tests/test_early.py`. Nothing deployed, nothing on the
  page. Don't change scoring in `cloud.py`/`server.py`; this experiment only reads.
- **Data:** production's raw log lives on the Fly volume at `/data/raw` (hourly `*.jsonl.xz`, the current hour
  plain `.jsonl`). List it with `fly ssh console -a smltr-snapshot -C "ls /data/raw"` and copy each file down with
  `fly ssh sftp get -a smltr-snapshot /data/raw/<file> <local dir>/<file>` into the session's scratchpad. Old
  and v1 lines both read through `server.logged(since, raw_dir)`.
- **Embeddings** (events don't exist without them): `python3 -m venv .venv && .venv/bin/pip install -r
  requirements.txt && .venv/bin/python embed.py --fetch`, then run everything with `.venv/bin/python`.
- **Reuse, don't rebuild:** `metrics.frames()` replays the log poll by poll through `server.score()` with
  in-process memory only, and captures each poll's events by wrapping `server.events`; extend that pattern to also
  keep each event's items, sources and pulls (`Window.headlines()` gives pulls). Event embeddings: average
  `embed.Embedder.vec(embed.text(title, desc))` over the event's headlines. `python3 metrics.py --raw <dir>` is a
  quick check that the copy and the model work.
- **Tracking gotcha:** matching events across polls by Jaccard ≥ 0.5 (as `metrics.py` does) breaks a fast-growing
  event into pieces (2 headlines → 5 is Jaccard 0.4). Match a new cluster to the previous one whose headlines it
  mostly still contains, and let a track survive a few minutes of missing polls, or growing stories will look
  "born" over and over.
- **Warm-up:** at the start of a replay everything looks newly born; only score events born after the first hour
  (the window's length), and note that events born in the last 6 hours can't be labelled yet.
- **Sanity case:** the FAA nationwide ground stop, first on Hacker News ("FAA issues national ground stop") around
  21:05 UTC on 2026-11-13, then across Google News and Mastodon. Its signals should rise early, before it tops
  the cloud.

### Risks

- Few positives early on, so results are noisy.
- Our sources are already trending lists, so lead time has a ceiling until raw feeds are added (Bluesky
  firehose, Hacker News newest).
- "Surprising" can come from clustering mistakes rather than news; the sanity case will show how much.
- Static embeddings blur specifics ("earthquake in Japan" sits near "earthquake in Turkey"), which can hide the
  surprise of a new instance of a familiar kind of event.

### Later rungs (if E1 works)

- **Drift:** track each event's path through embedding space and extrapolate it; surprise is leaving the path.
- **Trained predictor:** learn the next hour's events from months of the fact store. The embedding model stays
  frozen, so only the predictor learns and the usual collapse (everything mapped to one point) can't happen.
- **Story links:** events that keep sharing people, places or headlines strengthen a link between them, unused
  links decay ("fire together, wire together"), using the same running averages words already have.

### Results

- **Step 1 (harness), done.** `early.py` replays through `metrics.polls()` (`metrics.frames()` now builds on it),
  follows events with the containment rule and a 5-minute grace, marks splits with a parent (not scored as births),
  and writes one row per birth and age (15/30/60m) with every signal, the label and the lead time. Choices made
  along the way: "top 10" ranks words by surge, the page's size (`metrics.py`'s visibility ranks by score); surprise
  compares against events seen in the 6 hours *before birth*, each counting fully as expected from a pull of 3
  (`ATTN_FULL`, untuned); acceleration is the slope of the event's summed pull per 15 minutes. `--trace TEXT`
  prints any matching event poll by poll. Replays 20 minutes of log in under a second.
- **Step 2 (sanity case), done: the harness works, the event model doesn't yet.** Replayed production's log
  2026-11-13 15:19 to 2026-11-14 03:30 (32s): 489 tracks, 311 scored births, 130 old enough to label, 33 blew up (25%).
  The FAA ground stop:
  - **It never had a birth of its own.** Google Trends carried a *regional* NYC weather ground stop at 20:53 (plus
    a stray Wikipedia page); the nationwide story joined that track when HN posted it at 21:09. So its 15/30/60m
    scores describe the NYC story, and its words were already 4th-5th by surge at "birth": no lead time possible.
    This is the "familiar kind of event" risk, hit on the very first case.
  - **Spread and acceleration lit up, but late.** HN alone carried it for 38 minutes (7 posts, all low on the front
    page, pull 0.35 each). Google News, Mastodon and Bluesky arrived together at 21:47 (3 to 6 sources) and
    acceleration peaked at +7/15m around 21:58. Its words were already at rank 1 from 21:27, so on this case the
    cloud itself was ahead of both signals.
  - **Surprise was flat and uninformative** (0.75-0.81 throughout, the 67th percentile of births). Over all
    labelled births, those above median surprise blew up *less* often (12%, base rate 25%); spread at 15m did
    better (2+ sources: 41%). Small numbers, but surprise as defined is not yet a signal.
  - **Tracks drift.** The track also took in loosely related headlines ("FAA AI tool", "miami airport", "fox", a
    Van Hollen story) and one 22:07 split. Average-linkage events let a big story collect neighbours.
  - **Then: tracks own headlines, and far ones fork (`JOIN` = 0.4).** Measured first: every join test over the
    13 hours (751) has a median similarity of 0.57; under 0.4 a sample was mostly strays. Result: the ground-stop
    event dropped its strays (Van Hollen, "fox", "airline", JetBlue; 37 headlines left, all about flights or the
    outage) and splits stopped counting as births. Over all births, 2+ sources at 15m now blew up 50% of the time
    (base 28%, 134 labelled); surprise above median still only 15%.
  - **But forking can't split the FAA case: two real events, one topic.** The first national headline is 0.70
    alike to the 20:53 "ground stop" event, more than a typical join, so no similarity bar separates them. They
    were different events: the nationwide stop took effect at **20:54 UTC** (2:54 p.m. CT, per the FAA advisory as
    reported by News 9), while Google Trends dates the regional NYC weather search spike to 20:40. By coincidence
    our track was born one minute before the real stop, so the merge cost no lead time, but it did leave the
    story's words already 4th-5th in the cloud at "birth", which makes the case useless for measuring lead time.
    Timeline: stop 20:54, HN 21:09 (+15m), top word 21:27 (+33m), Google News/Mastodon/Bluesky 21:47 (+53m).
    Separating "same kind, new instance" needs more than headline similarity (named entities, scale words like
    "nationwide", or a jump in a track's rate of new headlines).
- **Embeddings: bigger and instruction-tuned models don't help.** `experiments/e1_embed_compare.py` scores models on
  137 hand-labelled join tests from the replay (`experiments/e1_join_labels.json`, labelled by Claude from the
  headlines: 64 same event, 54 same kind but a different event, 19 unrelated), the way the tracker decides a join.
  AUC 1.0 = perfect, 0.5 = chance. nomic-embed v1.5 didn't run (its own model code no longer works with the current
  `transformers` library).

  | Model | Size | Same vs different event | Same event vs unrelated | National-vs-national minus national-vs-NYC (bigger = easier to split) | ms/text (CPU) |
  |---|---|---|---|---|---|
  | potion (current, static) | 32M, 17MB | 0.89 | 0.97 | **+0.16** | 0.06 |
  | bge-small (contextual) | 33M | 0.90 | 0.96 | +0.11 | 6 |
  | Qwen3-Embedding-0.6B | 600M, ~1.2GB | 0.90 | 0.97 | +0.06 | 56 |
  | Qwen3-0.6B + "identify the specific news event" | same | 0.91 | 0.98 | +0.07 | 72 |

  At most +0.02 AUC for 1,000x the compute, and on the FAA probe the bigger models do *worse*: they rate the two ground
  stops more alike relative to each other. Every model separates unrelated headlines easily; telling apart two
  events of the same kind is where they all sit at about 0.9. The instruction helps a little but not enough.
- **Search terms were some of the glue, not most of it.** Google Trends items titled just "ground stop" and "faa
  ground stop" sat in the NYC event, and each Trends article carries its search term as its description. A search
  term names a topic, not an event, so `early.event_text()` now matches a trend on its headlines alone and each of
  those headlines without the term. With the texts the tracker really embeds, that took the national headlines
  from 0.61 to 0.55 alike to the NYC event: still well over the 0.4 join bar, so the FAA story still merges. Over
  the replay: 429 tracks (was 404), 31% of 137 labelled births blew up, 2+ sources at 15m 48%, surprise above
  median 16%. Kept, since it's right in principle, but it changes little.
- **Raising the bar isn't the answer either.** On the labelled pairs, a 0.55 bar would refuse 76% of different-event
  joins but also 16% of same-event ones (0.4 refuses 48% and 6%), and every wrongly refused join is a false birth,
  which is exactly what E1 must not produce. Splitting same-kind events needs information headline similarity
  doesn't carry: places and scale ("NYC" vs "nationwide"), cause ("weather" vs "communication issue"), or the jump
  in a track's rate of new headlines and sources (rung 4 below).
- **Jumps work: the best signal so far.** A *jump* is a track that is already going suddenly taking in new
  headlines: 3+ in 15 minutes, at 3x its rate over the hour before, at least 15 minutes after its birth or last
  jump. Each jump is scored like a birth, and both are now labelled only on what happens *after* the moment (a
  word reaching the top 10 when none was there, or 4+ sources when fewer). Over production's first 14 hours:

  | Flagged moment | Scored | Labelled | Blew up after |
  |---|---|---|---|
  | Birth (a new track) | 332 | 130 | 24% |
  | Jump (gap 15m, 3x) | 49 | 22 | **68%** |

  Gap 30m gave 65% of 17; ratio 2x gave more repeat jumps on one story for no gain. **The FAA case is caught:** the
  jump fires at **21:15**, 21 minutes after the stop took effect, 12 minutes before its word topped the cloud
  (21:27) and 32 minutes before Google News, Mastodon and Bluesky (21:47); its only other jump is at 00:56, close to
  when the stop was lifted (about 01:15). Caveats: 22 labelled jumps in one evening, the constants were picked on
  the same data they're scored on, and jumps happen on tracks that are already going, so part of the 68% may be
  "big stories get bigger". Step 4's held-out week and a size-matched baseline (B1/B2 on the same tracks) have to
  confirm it.
- **Jumps against baselines: jumps win, and the first label was too easy.** `early.py --baselines` lets each simple
  rule flag as many tracks each hour as jumped (46 flags over the evening), labelled the same way. Under the first
  label, flagging the most-sourced tracks scored **100%**: a story on 3 sources almost always reaches 4, and a big
  story flickering out of the top 10 for a minute "re-entered" it. With the label above:

  | Rule (46 flags) | Labelled | Blew up |
  |---|---|---|
  | **jump** | 18 | **56%** |
  | most new headlines in 15m | 18 | 44% |
  | B3 acceleration | 16 | 38% |
  | B0 random | | 22% |
  | B1 cloud rank (closest below the top 10) | 14 | 14% |
  | size | 15 | 13% |
  | B2 sources | 12 | 8% |

  Jumps are 2.5x random and ahead of every baseline; births blow up 24% of the time and jumps 53%. Still one
  evening and about 18 labelled flags per rule, with the jump settings tuned on the same data, so this is a
  direction, not a result. Next: the same comparison on newer days of the log, untouched by the tuning.
- **First held-out hours (14 Nov 03:30–12:03 UTC, the US night): no edge yet, and too few to tell.** Same settings,
  untouched by tuning: 25 jumps, but only moments before ~06:00 have their full 6h to be labelled, so 9 jump flags
  are labelled and 2 blew up (22%), the same as random, rank, acceleration and new headlines (22%), with sources and
  size at 0%. Of the 6 fully labelled jumps none blew up: they were sports previews, single Trends names and a
  Boebert primary loss already on 3 sources. The two that counted (Tomb of the Unknown Soldier 09:14, GTA VI 11:22)
  blew up within hours. Later jumps include Jensen Huang's resignation (06:29, already on 6 sources) and the
  Uber license breach (07:04, Mastodon first). Rerun after ~18:00 UTC, when every jump here has its 6h; until then
  this neither confirms nor overturns the 56%. Quiet night hours may simply have fewer stories that can blow up.
  - **Still open:** surprise per new
    headline rather than per event; HN's near-duplicate posts (7 in 22 minutes) as spread within one source;
    Trends' `since` as an early time.

## E2: Event titles and signatures (Phase 2 step 3)

### Question

What should name an event on the page: a sentence from a language model, or a few words the headlines themselves
agree on? And can those words also help decide which event a headline belongs to?

### Title bake-off (`experiments/titles_cases.py`, `titles_bakeoff.py`, `titles_phrases.py`)

52 events from production's 24 hours to 2026-11-14 15:40 UTC, each 30 minutes after birth (`titles_cases.md`): the
30 multi-source and 12 single-source events that rose highest, 8 at random, and the FAA ground stop. Eight models
through OpenRouter, one prompt (8 words or fewer, only facts 2+ headlines state), about $0.28 in all:

| Method | Titled | Mean words | Words in no headline | Cost / 52 | s / title |
|---|---|---|---|---|---|
| Opus 5.5 | 52 | 7.3 | 18% | $0.165 | 1.8 |
| Haiku 5.5 | 52 | 7.7 | 18% | $0.004 | 1.3 |
| Sonnet 5.5 | 52 | 8.6 | 20% | $0.084 | 1.5 |
| Gemma 4 26B | 42 | | | $0.022 | 40 |
| gpt-oss 20B | 48 | | | $0.002 | 1.4 |
| Llama 3.2 3B / Gemma 3 4B / Ministral 3B | 51-52 | 5.5-5.9 | 13-23% | ~$0.001 | 0.7 |
| shared n-gram / word graph (free) | 42 / 45 | 3.1 / 3.3 | 0% | 0 | 0 |

- Claude titles are accurate and readable; Haiku is nearly Opus at a fortieth of the price. All got the FAA case
  right (the nationwide stop, not NYC's).
- The small open models invent facts: "Putin, Zelenskyy meet on Ukraine", "Nvidia searches for three new CEOs",
  "Woman killed on Kansas soccer field" (the driver was the woman; two died). Gemma 4 was slow and often returned no
  JSON. Ruled out for now.
- A word check can't grade the Claude titles: most of their 18% new words are honest paraphrase ("signs" for "agrees
  to deal"). The free word-overlap "consensus" score put every method near 0.5.
- Phrases built only from shared words can't invent anything, but name *who* more than *what happened* ("Jake
  Bauers", "Ukraine talks") and find nothing for 7-10 events.

### Signatures (`experiments/signatures.py`)

The reframe: not a sentence but an anchor, "Jake Bauers · Brewers · Red Sox · deal": enough to know what the
event is about, with the headlines one click away. Class-based TF-IDF (as BERTopic names topics): a word's weight is
the share of the event's headlines using it times its rarity among the day's 541 events; names two headlines put side
by side stay whole; only words 2+ headlines use are shown, up to 6, in headline order. Free and deterministic.

- **Display** (`signatures_display.md`): mostly good anchors ("Van Hollen · Schumer Senate · majority leader",
  "Tanker · cruise ship · Mississippi River · Orleans", "Fritz · Musetti · Stockholm"). Weak where headlines share
  little: the fallback to one headline's words gives noise ("Trump · necessary · second-term · sidelines"), and
  "nationwide" lost out on the FAA event to "airports".
- **Matching**, on E1's 137 hand-labelled join tests (AUC, 1 perfect, 0.5 chance):

  | | same event vs same kind | vs unrelated | vs both |
  |---|---|---|---|
  | embedding (potion) | 0.89 | 0.97 | 0.91 |
  | signature | **0.93** | 0.94 | **0.93** |
  | mean of the two | 0.91 | 0.96 | 0.92 |

  The signature is better exactly where embeddings are weakest, telling a new instance from the same kind of event
  (names, places and teams are exact words; embeddings blur them); embeddings stay better at unrelated pairs. A plain
  mean doesn't combine them well; a gate (join only if both agree) or a learned mix is the next thing to try. On the
  FAA probe both keep the same gap (+0.16), so neither alone splits nationwide from NYC.

### Next

- Signatures on the page as the event's anchor, kept per event over time (they double as a free history).
- Try signature + embedding together in `tracker.py`'s join test and for reviving an ended event, measured on the
  labelled pairs and by `metrics.py`.
- LLM titles (Haiku) later, if at all, as a "read more" line under the anchor.

## E3: Signatures in event matching (Phase 2 step 3)

### Question

E2 found that a signature (signature.py's rare shared words) tells the same event from the same *kind* of event
better than embeddings do (0.93 vs 0.89 AUC), and that a plain mean of the two doesn't combine them. Do they work
together as a gate: (1) when a new headline joins an event, and (2) when "new" headlines are an ended event coming
back? Script: `experiments/e3_matching.py`; data: production's fact store to 2026-11-14 21:35 UTC (30 hours).

### Joining (E1's 137 hand-labelled join tests: 64 same event, 54 same kind, 19 unrelated)

| rule | same event refused | same kind taken | unrelated taken |
|---|---|---|---|
| embedding ≥ 0.4 (the rule until now) | 4 (6%) | 29 (54%) | 4 (21%) |
| embedding ≥ 0.55 | 10 (16%) | 13 (24%) | 1 (5%) |
| signature ≥ 0.1 | 2 (3%) | 15 (28%) | 3 (16%) |
| **embedding ≥ 0.4 and signature ≥ 0.1** | **4 (6%)** | **13 (24%)** | **2 (11%)** |
| either, or a weighted mean | no better at the same refusals | | |

The gate halves the same-kind strays at no cost in wrong refusals; raising the embedding bar alone gets there only
by refusing 16% of true joins. Signature rarity there was counted over the day's 541 events; over 100-250 (a
window's worth, as the tracker counts it) the gate takes 16-18 same-kind headlines, still against 29. Adopted as
`tracker.SIG_JOIN`.

### Reviving (every birth in the replay against the events that ended in the 24 hours before)

Of 572 births with an ended event to compare with, the 149 whose most alike ended event (by signature) was 0.12 or
more alike were labelled by hand: 67 the same story coming back (a game's preview, then its result; a ban
announced, then reported), 46 the same kind of thing, 36 unrelated (`e3_revival_labels.json`). On title and
description (as the tracker holds them):

| rule | revived | wrong | of the true returns |
|---|---|---|---|
| signature ≥ 0.3 (titles only) | 64 | 12 (19%) | 78% |
| signature ≥ 0.3, embedding ≥ 0.75 | 38 | 1 (3%) | 55% |
| **signature ≥ 0.4, embedding ≥ 0.7** | **43** | **0** | **64%** |
| signature ≥ 0.5, embedding ≥ 0.75 | 31 | 0 | 46% |

Those labels came from a replay with joins by embedding alone. With the join gate on, same-kind stories split into
small events of their own, and more of them wait to be revived: every revival the tracker made at looser bars
(signature 0.25, embedding 0.6) was labelled too (`e3_revived.json`), 12 of 66 wrong (another Nations League match,
another week's picks). At 0.4 and 0.7 it keeps 44, none of them wrong. Adopted as `REVIVE_SIG`, `REVIVE_EMB`.

### Together, on production's 24 hours (`metrics.py`)

| | before | after |
|---|---|---|
| blink-outs back within 1h | 586 | **384** (-34%) |
| events born | 688 | 774 |
| id churn | 0% | 0% |
| cloud | 135 words, 83 events | 131 words, 87 events |

More births: what the gate refuses becomes its own event instead of a stray in another. A replayed poll takes 42ms
and 153MB at peak.

### Caveats

- One labeller (Claude), from the headlines alone, and a stratified sample: the rates are rough.
- Revival needs the ended event's headline texts, which live only in memory: after a restart, only events that end
  from then on can come back.
- The FAA case (nationwide ground stop vs NYC's) is still not split: both stories share "ground stop" and "FAA".

## E5: What is a snapshot? (2026-11-15, exploratory; one rule adopted: the source curve)

**Question.** Open play with the fundamentals, after a survey of how others decide what is surprising (Twitter's
"velocity over its baseline", Google Trends' forecasting, SigniTrend's z-scores, Kleinberg's bursts, and in the brain
stimulus-specific adaptation on several timescales, prediction errors, divisive normalization, novelty vs surprise).
Which of those ideas would change what the cloud shows, and is there a more meaningful definition of the snapshot?

**Data.** Production's fact store, 46h (Fri 16:29 to Sun 15:59 UTC, 2,788 polls, 5,016 headlines, 1,053 events),
replayed through today's rules once by `experiments/e5_record.py`, which records every headline (pull, event, live)
and the served cloud per poll; `experiments/e5_snapshot.py` runs each part on that recording in seconds (output in
`experiments/e5_results.txt`). Stand-in for "what the internet is talking about": an event's **breadth**, the number
of platforms carrying it at that moment (7 sources live; Reddit and X not configured). The "top" is the 20 biggest
words.

### Findings

**The cloud is an early-warning instrument, and a good one.** Of the 34 stories that reached 3+ platforms, the cloud
showed a word of the story a median **2 hours before** it got there (74% early, 3 never shown). It covers a story
while it spreads, not once it has spread.

| | today |
|---|---|
| stories behind the top 20 words | median 8 (6-11) |
| the biggest story's share of the top | 35% (90th percentile 50%) |
| turnover | 8% of the top a minute, 44% in 15 minutes |
| stories on 3+ platforms with a word in the top (recall) | 43% |
| top words from a story on 2+ platforms (precision) | 95% |

**Other surprise measures don't beat today's.** Same top 20, ranked four ways (z and Bayesian computed as SigniTrend
and Itti-Baldi would, over the same 6h):

| measure | same top as today | turnover/min | recall 3+ | precision 2+ |
|---|---|---|---|---|
| **surge** (score above 6h mean, today) | – | 7% | **50%** | **95%** |
| ratio (×usual, Weber) | 31% | 7% | 46% | 92% |
| z (above usual by its usual swing) | 42% | 8% | 47% | 93% |
| Bayesian surprise (Poisson-style) | 36% | 7% | 46% | 92% |

(Surge's recall here is 50% vs 43% above because this recomputes every word's mean from the replay's start.)

**The 6h memory is close to the sweet spot.** Longer memory is steadier and covers a little more, but loses lead; 6h
was early most often:

| memory | turnover/min | recall 3+ | early on the wide stories |
|---|---|---|---|
| 1h | 10% | 46% | 75% |
| 3h | 8% | 49% | 78% |
| **6h** | **7%** | **50%** | **82%** |
| 12h | 6% | 53% | 70% |
| 24h | 5% | 53% | 65% |

(12h and 24h are only half warmed up on 46h of data.)

**Breadth trades lead for coverage.** Weighting size by the platforms carrying the word's story:

| size | recall 3+ | stories in the top | biggest's share | lead (median) |
|---|---|---|---|---|
| surge | 43% | 8 | 35% | −125m |
| surge × platforms | 48% | 7 | 40% | −44m |
| surge × platforms² | 50% | 6 | 45% | 0m |

A modest gain in coverage costs most of the lead and crowds the top with fewer stories.

**Stories instead of words** (top 5 events a minute): ranked by breadth they make a calm, readable front page
(2% turnover a minute, 3.9 platforms each, 53% of the wide stories); ranked by surge they turn into single-platform
search spikes (sports names from Google Trends: 2.2 platforms, 17%). Story-level surprise is noisier than word-level:
the 2+ stories rule is what keeps a lone search spike out of the cloud.

**Whose internet.** Share of headlines in the window → share of the stories behind the top words: Google News 18% →
36%, Mastodon 9% → 24%, Google Trends 22% → 13%, Bluesky 11% → 12%, Hacker News 15% → 10%, Wikipedia 13% → 4%,
YouTube 11% → 1%. The cloud is mostly the news as told by Google News and Mastodon: sources whose titles are written
sentences share words; search queries, page names and video titles rarely do.

**Novelty vs surprise.** Of the 46 stories that reached 3+ platforms, 48% were new (title words almost unlike any
story of the day before) and 15% a known story coming back. The cloud mixes both with no way to tell them apart.

**Absence.** Wide stories rarely stop abruptly: 16 left every live feed, 1 within 30 minutes of its widest moment
(median 146m). The "what just stopped" signal is too rare to show.

**Flicker.** In the whole cloud, 12% of a word's stays last 2 minutes or less, and about 5 words an hour come back
within 5 minutes of leaving. In the top, 27% of stays last 2 minutes or less; two thresholds (join at rank 20, leave
past 30) would cut that to 11% and turnover to 4%, but rank in the top only changes a word's size, not whether it is
on the page.

**The shape of attention.** One number a minute, the effective number of wide stories (exp of the entropy of their
pull shares), ranges 16-45, median 25. Most focused: Friday night's nationwide ground stop (18 stories, the top one
taking 21%) and Saturday's Jensen Huang resignation; most scattered: Sunday night (38). It reads like the internet's
pulse: how much one story has everyone's attention.

### Do the platforms overlap? (would X just repeat Mastodon and Bluesky?)

Over the 46h, the platforms each story reached during its life. Mastodon and Bluesky barely share stories: of the
123 stories on either, 18% were on both (of Bluesky's 104, 21% reached Mastodon; of Mastodon's 41, 54% reached
Bluesky). Of the 60 stories that reached 3+ platforms, Bluesky carried 75%, and 28 of them would have fallen below 3
platforms without it (Google News 28, Google Trends 24, Wikipedia 17, Mastodon 12, Hacker News 10, YouTube 1). Each
social network brought its own conversations, so X (and Reddit) would more likely widen the picture than repeat it;
untested, since neither is configured.

### The 2-headline minimum vs sources as a scaling factor

Asked: drop the rule that a word needs 2+ headlines, and let the number of sources scale its score instead, with
the jump from 1 to 2 the biggest. Rebuilt from the recorded headlines (approximate: no live/fading gate, no Google
Trends story grouping), sized by surge over 6h, top 20. `g` = 1, 2, 2.5, 2.75... for 1, 2, 3, 4 sources (each new
source adds half what the last did); today's factor is 1, 1.5, 2, 2.5.

| rule | turnover/min | recall 3+ | precision 2+ | single-platform words | stories | lead |
|---|---|---|---|---|---|---|
| today: 2+ headlines in one story, ×(1 + 0.5 per source) | 8% | 39% | 76% | 20% | 10 | −165m |
| **today's minimum, ×g** | 8% | 39% | **81%** | **12%** | 10 | **−165m** |
| no minimum, ×g, across all headlines | 9% | 32% | 60% | 0% | 13 | −135m |
| no minimum, ×g, the word's strongest story only | 8% | 39% | 89% | 14% | 9 | −32m |

- Single-headline words never reach the top 20 under any rule: one headline's pull is too small. What the minimum
  decides is the rest of the cloud: without it, 11% of the 140 words come from a single headline (all the words of a
  prominent one: "Allegedly, Engineered, Scarcity, Funding"), and more of them flicker (19% of stays 2m or less vs
  15%).
- Without the minimum and without "same story", generic words pile up across unrelated headlines: "State", "Game",
  "people", "Family", "Day", "Team".
- Keeping "same story" but dropping the minimum gives the cleanest top. Its median lead looks much shorter (−32m vs
  −165m), but story by story the two rules show the same timing: on the 30 wide stories both show, the median
  difference is 0 (identical on 15, later on 9, earlier on 6; bootstrap 90% interval 0 to 0). The leads are spread
  from about −7h to 0 (quartiles −414/−177/−6m vs −431/−58/0m), so the medians land at different points of a wide
  spread; the gap between them is not a real difference. Its real costs are elsewhere: single-headline words in the
  rest of the cloud and a little more flicker (below).
- **The curve alone is a free improvement**: with today's minimum kept, `g` keeps the lead, recall and turnover and
  cuts single-platform words in the top from 20% to 12%. **Adopted** as `cloud.spread()` (`RULES_VERSION` 4).
- Per-story + curve was built in the server too, and `metrics.py` on production's last 24h showed what the rebuild
  hid (it capped words at 140 and skipped the live/fading gate): with no minimum, far more words qualify than the
  cloud's 180 slots, single-headline words become 37% of it (7% of its biggest 30), and they trade places at the
  bottom. Not adopted:

  | `metrics.py`, last 24h | before | curve only | per-story + curve |
  |---|---|---|---|
  | words | 122 | 122 | 180 (at the cap) |
  | back within 1h of leaving | 497 | 506 | 3,047 |
  | top-10 median run | 6.0h | 5.7h | 4.4h |

### What a snapshot is

The data suggest the cloud is already a specific, defensible thing: **the wave front**, words rising across
separate stories against their last ~6 hours, which reaches stories about two hours before they are everywhere.
The better-known alternatives (z-scores, ratios, Bayesian surprise) don't improve it, and the one with a real gain,
breadth, turns it into a different thing: **the consensus**, what many platforms carry at once, steadier and later.
The two are different questions ("what's starting?" vs "what's everyone on?"), and the stories-by-breadth list
answers the second well. A third, cheap view came out of it: **focus**, how concentrated attention is right now.

Adopted from E5: the source curve (`cloud.spread()`, above). Threads, if ever wanted: focus as one number on the page; a "what everyone's on" view by breadth
next to the wave front; telling new stories from returning ones.

### Caveats

- 46 hours, one weekend, 7 live platforms (no Reddit, no X): breadth is out of 7, and Sunday's news is not Tuesday's.
- Breadth as ground truth favours text-heavy news sources; a story big on YouTube alone can't count.
- Lead is measured against reaching 3+ platforms, which is itself when sources pick a story up, not when people
  first cared.

## E6: Grouping hints (2026-11-15, one poll; no change shipped)

### Question
Can a short description written into an item's `desc` (which only the event grouping reads) steer the embeddings when
a title alone misleads them? The case: the Twitch stream "Rocket League · RocketLeague" was grouped into the Vulcan
rocket launch event (#278), bridged by Google Trends' bare topic "rocket", so the word "rocket" counted it.

### Method
`experiments/e6_hints.py`: one real poll of all nine sources (`experiments/e6_poll.json`, 448 headlines, from the
server's raw log), clustered as `server.events()` does, with each hint wording in Twitch streams' `desc`.

### Results

| Hint for a Twitch stream | Events | Biggest Twitch event | Twitch events shared with other sources | Rocket League |
|---|---|---|---|---|
| none (today) | 275 | 10 | 7 (Minecraft+YouTube, GTA+Wikipedia, LoL+YouTube…) | in the launch event |
| "A live Twitch stream of the video game G by S" | 256 | **30** (WoW, Minecraft, Overwatch, Fortnite merged) | 5 (Minecraft lost its YouTube link) | **own event** |
| "G" / "G (video game)" / "the video game G" | 264-266 | 17 (Just Chatting) | 7 | in the launch event |
| "G video game livestream" | 255 | 31 | 7 | in the launch event |
| "S playing the video game G" | 276 | 10 | 7 | in the launch event |

### Conclusion
With this static embedding model (a weighted average of word vectors), a hint either adds too little to move a title,
or adds shared wording that pulls every item of the source together. Only the long template fixed Rocket League, and
it cost more than it saved. Not shipped. A hint is worth trying only where it is a real, item-specific fact
(Wikipedia's short description of an article, say), and only after the same check: events, the biggest blob, and the
cross-source links kept.

### Other models (`experiments/e6_models.py`, same poll)
Each model's grouping threshold set so the plain poll splits into as many events as the current model's (275), since
each scores similarity on its own scale. Hints: none, the full sentence, and short ("the video game G").

| Model | Hint | Biggest Twitch event | Events shared by Twitch and others | Minecraft keeps YouTube | Rocket League grouped with |
|---|---|---|---|---|---|
| potion (current) | none | 10 | 7 | yes | **the Vulcan launch** (HN, Google News, Lemmy, Bluesky) |
| potion | full | 30 | 5 | no | only Rocket League |
| bge-small | none | 40 | 3 | yes | other Twitch streams + a League of Legends video |
| bge-small | full | 92 | 1 | no | Twitch blob |
| Qwen3-0.6B | none | 36 | 6 | yes | Twitch + HN + YouTube strays |
| Qwen3-0.6B | full | 81 | 0 | no | Twitch blob |
| **Qwen3-0.6B + "identify the specific news event or topic"** | **none** | **9** | **7** | **yes** | **only Rocket League** |
| Qwen3-0.6B + instruction | full | 97 | 0 | no | Twitch blob |

nomic-embed v1.5 didn't run (its model code no longer loads, as in E1).

- **Hints hurt every model.** The full sentence merges 30-97 streams; the bigger the model, the more it reads the
  shared sentence. The short hint is mostly harmless but doesn't help.
- **Only the instruction-tuned Qwen, with no hint, gets this case right** without blobs or lost links. But it is one
  case on one poll, E1's 137 labelled joins found it barely better than the current model (0.91 vs 0.89), it needs
  ~1.2GB of memory (the machine has 512MB) and ~60ms a headline on a laptop CPU, about 1,000x the current model.
- **Next, if this matters:** collect real grouping mistakes from production (cases like this one) into a labelled set
  and score models on that, rather than on one example.

## E7: A grouping test set (2026-11-15; labels awaiting Sam's check)

### Question
Is it worth paying for a better embedding model (or an LLM judge) to group headlines into stories? Answering that
needs real grouping decisions with known answers, not one example (E6's Rocket League).

### The set
- `experiments/e7_headlines.json`: production's last 48 hours (2,731 unique headlines; Lemmy and Twitch only for
  their first hour), each as its working item with the hours it was live.
- `experiments/e7_pairs.py` → `e7_pairs.json`: 135 pairs of headlines live in the same hour, sampled across bands of
  the current model's similarity (most between 0.25 and 0.45, around the grouping threshold of 0.35), 120 from
  different sources, 20 involving Twitch or Lemmy. Pairs inside one story (a trend and its headlines, a Lemmy
  cross-post) are left out.
- `e7_labels.json`: labelled by Claude from the headlines and descriptions: **E** should be grouped (the same story,
  or one specific subject: one game, one show, one saga), **T** the same kind of thing but a separate story, **U**
  unrelated. 49 E, 46 T, 40 U; 19 marked as close calls. Sam is checking them (review page on claude.ai).

### First scores (`experiments/e7_score.py`, before Sam's check)

| Model | E vs the rest (AUC) | E vs same-kind (AUC) | Best accuracy (cut) | At the app's threshold |
|---|---|---|---|---|
| potion (current) | **0.886** | **0.832** | 0.807 (0.414) | 0.756 (0.35) |
| bge-small | 0.876 | 0.816 | **0.859** (0.676) | |
| Qwen3-0.6B | 0.849 | 0.818 | 0.793 (0.592) | |
| Qwen3-0.6B + event instruction | 0.850 | 0.751 | 0.807 (0.700) | |

- **No bigger model ranks pairs better than the current one.** This matches E1 (137 tracker joins).
- **Bias to fix:** the pairs were chosen by the current model's similarity, which may favour it. Next: add pairs that
  the other candidates find borderline, then score again, with an embedding API and an LLM judge alongside.
- The app's threshold (0.35) groups a little too eagerly on these pairs (best cut 0.41); worth a look once the labels
  are checked, through `metrics.py` rather than these pairs alone.
