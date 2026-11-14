# Experiments

Ideas tested against the fact store before they shape the product. Each states a hypothesis, how it is measured,
what it must beat, and what would make us drop it. Results go under each experiment as they come in.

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

- **Event track.** Follow a cluster from poll to poll by headline overlap (Jaccard of URLs ≥ 0.5, as `metrics.py`
  matches events), so this runs offline before Phase 2's persistent events exist. Phase 2 replaces it later.
- **Blew up (label).** Within 6 hours, the event's words reach the cloud's top 10, *or* it is carried by 4 or more
  sources. The second test keeps the label from depending only on our own scoring.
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

1. [ ] **Harness:** `early.py` replays the fact store, tracks events, labels them and computes the signals, reusing
       `metrics.py`'s replay.
2. [ ] **Sanity case:** the FAA nationwide ground stop in production's first 10 hours (2026-11-13). Plot each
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

None yet.
