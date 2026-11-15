#!/usr/bin/env python3
"""EXPERIMENTAL, not used by the app. E5: what should "the snapshot" be? Plays with the fundamentals on a recorded replay (e5_record.py): what the cloud
shows today, other surprise measures (SigniTrend-style z-scores, ratios), events instead of words, breadth across
platforms, novelty vs resurgence, and stories that just stopped. Each part prints its findings; see EXPERIMENTS.md E5.
Dev only. Run: .venv/bin/python experiments/e5_snapshot.py FILE.pkl.gz [part ...]
"""
import gzip, math, os, pickle, statistics as st, sys, time
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

TOP = 20          # words a glance takes in: the biggest 20 of the cloud
USUAL, RECENT, QUICK = 6 * 3600, 3600, 15 * 60


def load(path):
    with gzip.open(path, "rb") as f:
        return pickle.load(f)


def hhmm(t):
    return time.strftime("%a %H:%M", time.gmtime(t))


class Ewm:
    """Running mean and variance over about tau seconds (West's exponentially weighted form), sampled each poll."""
    def __init__(self, tau):
        self.tau, self.mean, self.var, self.t = tau, None, 0.0, None

    def add(self, t, x):
        if self.mean is None:
            self.mean, self.t = x, t
            return
        a = 1 - math.exp(-(t - self.t) / self.tau)
        d = x - self.mean
        self.mean += a * d
        self.var = (1 - a) * (self.var + a * d * d)
        self.t = t


def series(data):
    """Per event, per poll: (headlines, live headlines, sources, summed pull). Also each event's label: its most common
    title words, for printing."""
    ev = defaultdict(dict)
    for i, p in enumerate(data["polls"]):
        acc = defaultdict(lambda: [0, 0, set(), 0.0])
        for u, sid, pull, e, live in p["heads"]:
            if e is None:
                continue
            a = acc[e]
            a[0] += 1
            a[1] += live
            a[2].add(sid)
            a[3] += pull
        for e, (n, nl, srcs, pull) in acc.items():
            ev[e][i] = (n, nl, len(srcs), pull, frozenset(srcs))
    return ev


def titles_of(data, e, i=None, k=3):
    meta, out = data["meta"], []
    polls = data["polls"] if i is None else [data["polls"][i]]
    for p in polls:
        for u, sid, pull, ee, live in p["heads"]:
            if ee == e and meta[u][2] not in out:
                out.append(meta[u][2])
        if len(out) >= k:
            break
    return out[:k]


def word_events(data, i):
    """{word key: its main event} at poll i: the event most of its stories belong to."""
    ev = {u: e for u, sid, pull, e, live in data["polls"][i]["heads"]}
    out = {}
    for w in data["polls"][i]["words"]:
        c = Counter(ev.get(u) for u in w["stories"])
        out[w["key"]] = c.most_common(1)[0][0]
    return out


def jacc(a, b):
    return len(a & b) / len(a | b) if a | b else 1.0


def top_by(words, key, n=TOP):
    return [w["key"] for w in sorted(words, key=lambda w: -key(w))[:n]]


def anatomy(data, evs):
    """Part A: what today's cloud is. Its 20 biggest words (by surge, as the page sizes them): how many stories they
    come from, how much the biggest story takes, how fast they change, and whether they are the stories most platforms
    carry."""
    polls = data["polls"]
    n_ev, share, churn1, churn15, dwell, cur = [], [], [], [], [], {}
    tops = []
    for i, p in enumerate(polls):
        top = top_by(p["words"], lambda w: w["surge"])
        tops.append(top)
        we = word_events(data, i)
        c = Counter(we[k] for k in top)
        n_ev.append(len(c))
        share.append(c.most_common(1)[0][1] / len(top) if top else 0)
        if i:
            churn1.append(1 - jacc(set(top), set(tops[i - 1])))
        if i >= 15:
            churn15.append(1 - jacc(set(top), set(tops[i - 15])))
        for k in top:
            cur[k] = cur.get(k, 0) + 1
        for k in [k for k in cur if k not in top]:
            dwell.append(cur.pop(k))
    q = lambda xs, p: sorted(xs)[int(p * (len(xs) - 1))]
    print(f"\n== A. today's cloud, top {TOP} words by surge, {len(polls)} polls ({len(polls) / 60:.0f}h)")
    print(f"stories among them: median {st.median(n_ev)}, 10-90% {q(n_ev, .1)}-{q(n_ev, .9)}")
    print(f"biggest story's share of them: median {st.median(share):.0%}, 90% {q(share, .9):.0%}")
    print(f"turnover: {st.mean(churn1):.0%} of the top changes a minute, {st.mean(churn15):.0%} in 15 minutes")
    print(f"time in the top: median {st.median(dwell)}m, 90% {q(dwell, .9)}m; {sum(d <= 2 for d in dwell) / len(dwell):.0%}"
          " of stays last 2 minutes or less")
    return tops


def breadth(data, evs, tops, label="today's cloud"):
    """Part B: is the cloud showing what the internet as a whole is talking about? Ground truth stand-in: an event's
    breadth, the number of different platforms carrying it at that moment (the strongest sign many separate crowds are
    on it). Recall: of the events on 3+ platforms right now, the share with a word in the top. Precision: of the top
    words, the share whose story is on 2+ platforms."""
    rec, prec, wide_n = [], [], []
    for i, top in enumerate(tops):
        wide = {e for e, s in evs.items() if i in s and s[i][2] >= 3 and e is not None and e >= 0}
        we = word_events(data, i)
        shown = {we[k] for k in top if k in we}
        wide_n.append(len(wide))
        if wide:
            rec.append(len(wide & shown) / len(wide))
        if top:
            prec.append(sum(1 for k in top if k in we and evs.get(we[k], {}).get(i, (0, 0, 0))[2] >= 2) / len(top))
    print(f"\n== B. breadth ({label})")
    print(f"events on 3+ platforms at once: median {st.median(wide_n)} a minute, max {max(wide_n)}")
    print(f"recall: {st.mean(rec):.0%} of those have a word in the top {TOP}; precision: {st.mean(prec):.0%} of top"
          " words come from a story on 2+ platforms")
    return st.mean(rec), st.mean(prec)


def measures(data):
    """Each word's score history, followed poll by poll (0 while out of the cloud), giving four ways to say how unusual
    its score is right now:
      surge   score above its 6h mean (today's size)
      ratio   (score + 1) / (6h mean + 1)        how many times its usual (Weber: the same jump means less on a big word)
      z       (score - 6h mean) / (6h sd + 1)    SigniTrend: above its usual by how many of its usual swings
      bayes   a Poisson-style surprise: score x log(score / mean) - (score - mean), the information in seeing this score
              when the mean was expected, roughly how much one's belief about the word must move (Itti & Baldi)
    Returns per poll {key: {measure: value}}."""
    mem, out = {}, []
    for p in data["polls"]:
        t, now = p["t"], {w["key"]: w["score"] for w in p["words"]}
        vals = {}
        for k in set(mem) | set(now):
            x = now.get(k, 0.0)
            m = mem.setdefault(k, Ewm(USUAL))
            mean, sd = (m.mean if m.mean is not None else x), math.sqrt(m.var)
            if k in now:
                b = x * math.log((x + .1) / (mean + .1)) - (x - mean)
                vals[k] = {"surge": max(0.0, x - mean), "ratio": (x + 1) / (mean + 1), "z": (x - mean) / (sd + 1),
                           "bayes": b if x > mean else 0.0}
            m.add(t, x)
        out.append(vals)
    return out


def compare_measures(data, evs, base_tops):
    """Part C: the same cloud ranked by each measure: how much its top agrees with today's, how stable it is, and how
    well it covers what many platforms carry."""
    vals = measures(data)
    print(f"\n== C. other ways to say 'unusual' (top {TOP})")
    print(f"{'measure':8s} {'same as today':>13s} {'turnover/min':>12s} {'recall 3+':>9s} {'precision 2+':>12s}")
    res = {}
    for name in ("surge", "ratio", "z", "bayes"):
        tops = [top_by([{"key": k, **v} for k, v in vs.items()], lambda w: w[name]) for vs in vals]
        agree = st.mean(jacc(set(a), set(b)) for a, b in zip(tops, base_tops) if a and b)
        churn = st.mean(1 - jacc(set(a), set(b)) for a, b in zip(tops[1:], tops))
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            r, pr = breadth(data, evs, tops)
        res[name] = tops
        print(f"{name:8s} {agree:13.0%} {churn:12.0%} {r:9.0%} {pr:12.0%}")
    return vals, res


def event_view(data, evs, n=5):
    """Part D: the snapshot as stories, not words. Ranks the events of 2+ headlines each poll by:
      mass     summed pull now (how high up its feeds it sits)
      surge    mass above its own 6h mean (today's word rule, applied to the story)
      breadth  platforms carrying it, then mass
      wide+new breadth x surge share: wide stories, as far as they are new today
    and reports, for the top n: turnover a minute, mean platforms, and recall of the 3+ platform events."""
    polls = data["polls"]
    mem = {}
    ranks = defaultdict(list)
    for i, p in enumerate(polls):
        t = p["t"]
        cur = {e: s[i] for e, s in evs.items() if i in s and e is not None and e >= 0 and s[i][0] >= 2}
        sc = defaultdict(dict)
        for e, (nh, nl, nsrc, mass, srcs) in cur.items():
            m = mem.setdefault(e, Ewm(USUAL))
            mean = m.mean if m.mean is not None else mass
            sur = max(0.0, mass - mean)
            sc["mass"][e] = mass
            sc["surge"][e] = sur
            sc["breadth"][e] = nsrc + mass / 1000
            sc["wide+new"][e] = nsrc * (sur / mass if mass else 0) + mass / 1000
        for e, m in mem.items():   # every event seen so far, 0 while gone (cur's were all added above)
            m.add(t, cur[e][3] if e in cur else 0.0)
        for name, d in sc.items():
            ranks[name].append(sorted(d, key=lambda e: -d[e])[:n])
    print(f"\n== D. stories instead of words (top {n} events)")
    print(f"{'ranked by':9s} {'turnover/min':>12s} {'platforms':>9s} {'recall 3+':>9s}")
    for name, tops in ranks.items():
        churn = st.mean(1 - jacc(set(a), set(b)) for a, b in zip(tops[1:], tops))
        plat = st.mean(st.mean(evs[e][i][2] for e in top) for i, top in enumerate(tops) if top)
        rec = []
        for i, top in enumerate(tops):
            wide = {e for e, s in evs.items() if i in s and s[i][2] >= 3 and e is not None and e >= 0}
            if wide:
                rec.append(len(wide & set(top)) / len(wide))
        print(f"{name:9s} {churn:12.0%} {plat:9.1f} {st.mean(rec):9.0%}")
    return ranks


def show_moment(data, evs, ranks, i, vals=None):
    """One moment, three ways: today's top words, the top stories by breadth, by surge."""
    p = data["polls"][i]
    print(f"\n-- {hhmm(p['t'])} UTC")
    top = top_by(p["words"], lambda w: w["surge"], 12)
    lab = {w["key"]: w["label"] for w in p["words"]}
    print("  cloud (surge):", ", ".join(lab[k] for k in top))
    if vals:
        z = top_by([{"key": k, **v} for k, v in vals[i].items()], lambda w: w["z"], 12)
        print("  cloud (z):    ", ", ".join(lab[k] for k in z))
    for name in ("breadth", "surge"):
        print(f"  stories by {name}:")
        for e in ranks[name][i]:
            nh, nl, nsrc, mass, srcs = evs[e][i]
            print(f"    [{nsrc} platforms, {nh} headlines] {titles_of(data, e, i, 1)[0][:90]}")


def novelty(data, evs, day=86400):
    """Part E: novelty vs surprise (Barto et al.). For each event that reaches 3+ platforms: when it was born, how alike
    its words were to anything in the 24h before (Jaccard of title words against every earlier event). Low = a known
    story coming back louder (surprise); high = something new (novelty)."""
    import cloud
    first, words = {}, defaultdict(set)
    for i, p in enumerate(data["polls"]):
        for u, sid, pull, e, live in p["heads"]:
            if e is None or e < 0:
                continue
            first.setdefault(e, i)
            if len(words[e]) < 60:
                words[e] |= {w.lower() for w in cloud.tokenize(data["meta"][u][2]) if cloud.term_ok(w, w.lower())}
    wide = [e for e, s in evs.items() if e is not None and e >= 0 and max(v[2] for v in s.values()) >= 3]
    rows = []
    for e in wide:
        t0 = data["polls"][first[e]]["t"]
        earlier = [f for f, i in first.items() if f != e and t0 - day <= data["polls"][i]["t"] < t0 - 600]
        best = max(earlier, key=lambda f: jacc(words[e], words[f]), default=None)
        rows.append((1 - (jacc(words[e], words[best]) if best else 0), e, best))
    rows.sort()
    nov = [r[0] for r in rows]
    print(f"\n== E. novelty of the {len(rows)} stories that reached 3+ platforms")
    print(f"novelty (1 - word overlap with the closest story of the day before): median {st.median(nov):.2f}; "
          f"{sum(x < .8 for x in nov) / len(nov):.0%} under 0.8 (a known story again), "
          f"{sum(x >= .95 for x in nov) / len(nov):.0%} at 0.95+ (new)")
    for x, e, b in rows[:4] + rows[-4:]:
        print(f"  {x:.2f}  {titles_of(data, e, None, 1)[0][:70]}" + (f"\n        ~ {titles_of(data, b, None, 1)[0][:70]}" if b and x < .9 else ""))
    return rows


def stopped(data, evs):
    """Part F: absence as news (the dopamine dip). Stories on 3+ platforms whose live headlines all disappeared within
    30 minutes of that peak, vs ones that faded slowly."""
    polls, rows = data["polls"], []
    for e, s in evs.items():
        if e is None or e < 0:
            continue
        idx = sorted(s)
        peak = max(idx, key=lambda i: (s[i][2], s[i][1]))
        if s[peak][2] < 3 or s[peak][1] < 3:
            continue
        gone = next((i for i in idx if i > peak and s[i][1] == 0), None)
        if gone is None:
            continue
        mins = (polls[gone]["t"] - polls[peak]["t"]) / 60
        rows.append((mins, e, peak))
    fast = [r for r in rows if r[0] <= 30]
    print(f"\n== F. stories that stopped: {len(rows)} of the wide ones left every live feed; {len(fast)} within 30m of"
          f" their widest moment (median {st.median([r[0] for r in rows]) if rows else 0:.0f}m)")
    for m, e, pk in sorted(fast)[:6]:
        print(f"  {m:3.0f}m after {hhmm(polls[pk]['t'])}: {titles_of(data, e, pk, 1)[0][:80]}")
    return rows



def word_platforms(data, evs, i):
    """{word key: platforms carrying its main event right now}."""
    we = word_events(data, i)
    return {k: evs.get(e, {}).get(i, (0, 0, 1))[2] for k, e in we.items()}


def weighted(data, evs):
    """Part G: today's surge, weighted by breadth: size = surge x platforms carrying the word's story. One multiplier on
    the existing rule; does it cover more of what many platforms carry, without slowing or churning the cloud?"""
    tops = {"surge": [], "surge x platforms": [], "surge x platforms^2": []}
    for i, p in enumerate(data["polls"]):
        wp = word_platforms(data, evs, i)
        tops["surge"].append(top_by(p["words"], lambda w: w["surge"]))
        tops["surge x platforms"].append(top_by(p["words"], lambda w: w["surge"] * wp.get(w["key"], 1)))
        tops["surge x platforms^2"].append(top_by(p["words"], lambda w: w["surge"] * wp.get(w["key"], 1) ** 2))
    import contextlib, io
    print(f"\n== G. surge weighted by breadth (top {TOP})")
    print(f"{'size':20s} {'turnover/min':>12s} {'recall 3+':>9s} {'stories':>7s} {'biggest':>7s}")
    for name, ts in tops.items():
        churn = st.mean(1 - jacc(set(a), set(b)) for a, b in zip(ts[1:], ts))
        with contextlib.redirect_stdout(io.StringIO()):
            r, pr = breadth(data, evs, ts)
        n_ev, big = [], []
        for i, top in enumerate(ts):
            c = Counter(word_events(data, i)[k] for k in top)
            n_ev.append(len(c))
            big.append(c.most_common(1)[0][1] / len(top) if top else 0)
        print(f"{name:20s} {churn:12.0%} {r:9.0%} {st.median(n_ev):7.0f} {st.median(big):7.0%}")
    return tops


def hysteresis(data, tops, enter=TOP, leave=30):
    """Part H: flicker. Kleinberg's bursts cost something to switch state; the simplest form is two thresholds: a word
    joins the top at rank <= 20 but leaves only past rank 30. Short stays and turnover, before and after."""
    def stays(ts):
        cur, out = {}, []
        for top in ts:
            for k in top:
                cur[k] = cur.get(k, 0) + 1
            for k in [k for k in cur if k not in top]:
                out.append(cur.pop(k))
        return out
    sticky, held = [], set()
    for i, p in enumerate(data["polls"]):
        rank = {k: r for r, k in enumerate(top_by(p["words"], lambda w: w["surge"], 10 ** 6))}
        held = {k for k in held if rank.get(k, 10 ** 6) < leave} | {k for k in rank if rank[k] < enter}
        sticky.append(sorted(held, key=lambda k: rank[k]))
    print(f"\n== H. flicker: join the top at rank {enter}, leave past rank {leave}")
    for name, ts in (("today", tops), ("two thresholds", sticky)):
        s = stays(ts)
        churn = st.mean(1 - jacc(set(a), set(b)) for a, b in zip(ts[1:], ts))
        print(f"{name:15s} turnover {churn:.0%}/min, stays of 2m or less {sum(x <= 2 for x in s) / len(s):.0%}, "
              f"median stay {st.median(s)}m, words shown {st.mean(len(t) for t in ts):.0f}")


def platforms(data, tops):
    """Part I: whose internet is it? Each platform's share of the headlines in the window vs its share of the stories
    behind the top words."""
    heads, shown = Counter(), Counter()
    for i, p in enumerate(data["polls"]):
        src = {u: sid for u, sid, pull, e, live in p["heads"]}
        for u, sid, *_ in p["heads"]:
            heads[sid] += 1
        top = set(tops[i])
        for w in p["words"]:
            if w["key"] in top:
                for u in w["stories"]:
                    shown[src.get(u, "?")] += 1
    H, S = sum(heads.values()), sum(shown.values())
    print("\n== I. platforms: share of headlines in the window -> share of the stories behind the top words")
    for sid, n in heads.most_common():
        print(f"  {sid:8s} {n / H:5.0%} -> {shown[sid] / S:5.0%}")


def timing(data, evs, tops_by):
    """Part K: does the cloud show a story before or after it spreads? For each story that reaches 3+ platforms: when
    its first word entered the top, minus when it first stood on 3 platforms. Negative = the cloud was early."""
    polls = data["polls"]
    print("\n== K. lead: first word in the top, minus first time on 3+ platforms (minutes; negative = early)")
    wide = {}
    for e, s in evs.items():
        if e is None or e < 0:
            continue
        hit = [i for i in sorted(s) if s[i][2] >= 3]
        if hit and hit[0] > 60:   # skip stories already wide in the first hour of the replay
            wide[e] = hit[0]
    for name, ts in tops_by.items():
        first = {}
        for i, top in enumerate(ts):
            we = word_events(data, i)
            for k in top:
                e = we.get(k)
                if e in wide and e not in first:
                    first[e] = i
        d = [(polls[first[e]]["t"] - polls[w]["t"]) / 60 for e, w in wide.items() if e in first]
        miss = len(wide) - len(d)
        print(f"  {name:20s} median {st.median(d):+5.0f}m, early in {sum(x < 0 for x in d) / len(d):.0%}, "
              f"never shown {miss} of {len(wide)}")



def memory(data, evs):
    """Part L: how long should "usual" remember? Surge against a running mean over 1h to 24h (today: 6h): turnover,
    recall of the 3+ platform stories, and lead on them. The replay starts with no memory, so the first hours of the
    long memories are skipped from the comparison by starting it 6h in."""
    import contextlib, io
    out = {}
    for tau_h in (1, 3, 6, 12, 24):
        mem, ts = {}, []
        for p in data["polls"]:
            t, now = p["t"], {w["key"]: w["score"] for w in p["words"]}
            sur = {}
            for k in set(mem) | set(now):
                x = now.get(k, 0.0)
                m = mem.setdefault(k, Ewm(tau_h * 3600))
                if k in now:
                    sur[k] = max(0.0, x - (m.mean if m.mean is not None else x))
                m.add(t, x)
            ts.append(sorted(sur, key=lambda k: -sur[k])[:TOP])
        out[f"{tau_h}h"] = ts
    skip = 360
    sub = {"meta": data["meta"], "polls": data["polls"][skip:]}
    subevs = {e: {i - skip: v for i, v in s.items() if i >= skip} for e, s in evs.items()}
    print(f"\n== L. how long 'usual' remembers (from 6h into the replay)")
    print(f"{'memory':7s} {'turnover/min':>12s} {'recall 3+':>9s}")
    for name, ts in out.items():
        ts = ts[skip:]
        churn = st.mean(1 - jacc(set(a), set(b)) for a, b in zip(ts[1:], ts))
        with contextlib.redirect_stdout(io.StringIO()):
            r, pr = breadth(sub, subevs, ts)
        print(f"{name:7s} {churn:12.0%} {r:9.0%}")
    timing(sub, subevs, {k: v[skip:] for k, v in out.items()})


def blinks(data):
    """Part M: flicker in the whole cloud (not just its top): a word that leaves the cloud and is back within 5 minutes,
    and words whose whole stay is 2 minutes or less."""
    present, gone, blink, short, stay = {}, {}, 0, 0, {}
    n = 0
    for i, p in enumerate(data["polls"]):
        now = {w["key"] for w in p["words"]}
        for k in now:
            if k in gone and i - gone.pop(k) <= 5:
                blink += 1
            stay[k] = stay.get(k, 0) + 1
        for k in [k for k in stay if k not in now]:
            short += stay.pop(k) <= 2
            n += 1
            gone[k] = i
    print(f"\n== M. whole cloud: {st.mean(len(p['words']) for p in data['polls']):.0f} words a minute; "
          f"{blink / (len(data['polls']) / 60):.0f} come back within 5m of leaving, per hour; "
          f"{short / n:.0%} of stays last 2m or less")



def focus(data, evs):
    """Part N: the shape of attention, one number per minute. Among stories on 2+ platforms, the effective number of
    stories (exp of the entropy of their pull shares): 1 = everyone on one story, 10 = spread over ten. Prints its range
    and the most and least focused hours, with what was on top."""
    rows = []
    for i, p in enumerate(data["polls"]):
        cur = {e: s[i] for e, s in evs.items() if i in s and e is not None and e >= 0 and s[i][2] >= 2}
        tot = sum(v[3] for v in cur.values())
        if not tot:
            continue
        sh = [v[3] / tot for v in cur.values() if v[3] > 0]
        eff = math.exp(-sum(x * math.log(x) for x in sh))
        top = max(cur, key=lambda e: cur[e][3])
        rows.append((p["t"], eff, cur[top][3] / tot, top, i))
    hourly = defaultdict(list)
    for t, eff, share, top, i in rows:
        hourly[int(t // 3600)].append((eff, share, top, i))
    hrs = sorted((st.mean(x[0] for x in v), h, v) for h, v in hourly.items())
    effs = [r[1] for r in rows]
    print(f"\n== N. focus: effective number of wide stories, median {st.median(effs):.1f}, "
          f"range {min(effs):.1f}-{max(effs):.1f}")
    for label, pick in (("most focused hours", hrs[:3]), ("most scattered hours", hrs[-3:])):
        print(f"  {label}:")
        for eff, h, v in pick:
            e, i = Counter(x[2] for x in v).most_common(1)[0][0], v[len(v) // 2][3]
            print(f"    {hhmm(h * 3600)}  {eff:4.1f} stories, top takes {st.mean(x[1] for x in v):.0%}: "
                  f"{titles_of(data, e, None, 1)[0][:60]}")



def g_sources(n):
    """1 source 1, 2 sources 2, 3 sources 2.5, 4 sources 2.75...: each new source adds half what the one before did,
    so the jump from one to two is the biggest."""
    return 3 - 2 * 0.5 ** (n - 1)


def rebuild(data, rule):
    """The cloud's words rebuilt from each poll's recorded headlines (every headline in the window, at its pull), under
    a rule, then sized by surge over 6h as today. rule "today": cloud.build's (2+ headlines of one event, score = summed
    pull x (1 + 0.5 per extra source)); "scaled": no minimum, score = summed pull x g_sources(sources), across every
    headline with the word; "per-story": no minimum, but only the word's strongest story counts, x g_sources.
    Approximates the server: no live/fading gate and no Google Trends story grouping. Returns polls like recorded."""
    import cloud
    toks, out, mem = {}, [], {}
    for p in data["polls"]:
        t, terms = p["t"], {}
        for u, sid, pull, e, live in p["heads"]:
            if u not in toks:
                ks, seen = [], set()
                for raw in cloud.tokenize(data["meta"][u][2]):
                    k = raw.lower()
                    if k not in seen and cloud.term_ok(raw, k):
                        seen.add(k)
                        ks.append((k, raw))
                toks[u] = ks
            for k, raw in toks[u]:
                d = terms.setdefault(k, {"label": raw, "hits": []})
                if raw[0].isupper() and not d["label"][0].isupper():
                    d["label"] = raw
                d["hits"].append((u, sid, pull, e))
        words = []
        for k, d in terms.items():
            hits = d["hits"]
            if rule in ("today", "today+curve"):
                per = defaultdict(set)
                for u, sid, pull, e in hits:
                    per[e].add(u)
                hits = [h for h in hits if h[3] is not None and len(per[h[3]]) >= 2]
                if len({h[0] for h in hits}) < 2:
                    continue
            if rule == "per-story":   # no minimum, but a word counts within one story: its strongest one
                per = defaultdict(list)
                for h in hits:
                    per[h[3] if h[3] is not None else ("own", h[0])].append(h)
                hits = max(per.values(), key=lambda hs: sum(h[2] for h in hs) * g_sources(len({h[1] for h in hs})))
            srcs = {h[1] for h in hits}
            mass = sum(h[2] for h in hits)
            f = (1 + 0.5 * (len(srcs) - 1)) if rule == "today" else g_sources(len(srcs))   # "today+curve": today's
                                                                                          # minimum, g_sources' curve
            words.append({"key": k, "label": d["label"], "score": mass * f, "sources": sorted(srcs),
                          "stories": [h[0] for h in hits], "n": len({h[0] for h in hits})})
        words.sort(key=lambda w: -w["score"])
        words = words[:140]
        for w in words:
            m = mem.setdefault(w["key"], Ewm(USUAL))
            mean = m.mean if m.mean is not None else w["score"]
            w["surge"] = max(0.0, w["score"] - mean)
        now = {w["key"]: w["score"] for w in words}
        for k, m in mem.items():
            m.add(t, now.get(k, 0.0))
        out.append({"t": t, "heads": p["heads"], "words": words})
    return {"meta": data["meta"], "polls": out}


def scaled(data, evs):
    """Part O: drop the 2-headline minimum and let sources scale instead (g_sources). Same measures as before, plus
    how many of the top words now stand on a single headline or a single platform."""
    import contextlib, io
    print(f"\n== O. the 2-headline minimum vs sources as a scaling factor (top {TOP}, rebuilt from the headlines)")
    print(f"{'rule':11s} {'turnover/min':>12s} {'recall 3+':>9s} {'precision 2+':>12s} {'1 headline':>10s} "
          f"{'1 platform':>10s} {'stories':>7s}")
    res = {}
    for rule in ("today", "today+curve", "scaled", "per-story"):
        d = rebuild(data, rule)
        tops = [top_by(p["words"], lambda w: w["surge"]) for p in d["polls"]]
        churn = st.mean(1 - jacc(set(a), set(b)) for a, b in zip(tops[1:], tops))
        with contextlib.redirect_stdout(io.StringIO()):
            r, pr = breadth(d, evs, tops)
        one_h, one_p, n_ev = [], [], []
        for p, top in zip(d["polls"], tops):
            ws = {w["key"]: w for w in p["words"]}
            one_h.append(sum(ws[k]["n"] == 1 for k in top) / max(1, len(top)))
            one_p.append(sum(len(ws[k]["sources"]) == 1 for k in top) / max(1, len(top)))
        for i, top in enumerate(tops):
            n_ev.append(len({word_events(d, i).get(k) for k in top}))
        print(f"{rule:11s} {churn:12.0%} {r:9.0%} {pr:12.0%} {st.mean(one_h):10.0%} {st.mean(one_p):10.0%} "
              f"{st.median(n_ev):7.0f}")
        res[rule] = (d, tops)
    timing(data, evs, {k: v[1] for k, v in res.items()})
    for frac in (.3, .6, .95):
        i = int(frac * (len(data["polls"]) - 1))
        print(f"\n-- {hhmm(data['polls'][i]['t'])} UTC")
        for rule, (d, tops) in res.items():
            ws = {w["key"]: w for w in d["polls"][i]["words"]}
            print(f"  {rule:7s}", ", ".join(ws[k]["label"] + ("¹" if ws[k]["n"] == 1 else "") for k in tops[i][:16]))
    print("  (¹ a word from a single headline)")



def overlap(data, evs):
    """Part P: do the platforms repeat each other? For every event, the platforms it reached during its life; for each
    platform, the share of its stories each other platform also carried, and how many of the stories that reached 3+
    platforms would fall below 3 without it."""
    reach = {e: frozenset().union(*(v[4] for v in s.values())) for e, s in evs.items() if e is not None and e >= 0}
    S = sorted({sid for r in reach.values() for sid in r})
    print("\n== P. overlap: of a row platform's stories, the share the column platform also carried (diagonal: count)")
    print("        " + " ".join(f"{c:>7s}" for c in S))
    for a in S:
        A = [e for e, r in reach.items() if a in r]
        print(f"{a:7s} " + " ".join(f"{len(A):7d}" if a == b else
                                    f"{sum(1 for e in A if b in reach[e]) / len(A):7.0%}" for b in S))
    wide = [e for e, r in reach.items() if len(r) >= 3]
    print(f"stories that reached 3+ platforms: {len(wide)}; without each platform, how many fall below 3:")
    print("  " + ", ".join(f"{a} {sum(1 for e in wide if a in reach[e] and len(reach[e] - {a}) < 3)}" for a in S))


def main():
    path = sys.argv[1]
    parts = set(sys.argv[2:]) or set("ABCDEFGHIKLMNOP")
    data = load(path)
    evs = series(data)
    print(f"{len(data['polls'])} polls, {hhmm(data['polls'][0]['t'])} to {hhmm(data['polls'][-1]['t'])} UTC, "
          f"{len(data['meta'])} headlines, {sum(1 for e in evs if e is not None and e >= 0)} events")
    tops = anatomy(data, evs)
    if "B" in parts:
        breadth(data, evs, tops)
    vals = None
    if "C" in parts:
        vals, _ = compare_measures(data, evs, tops)
    if "D" in parts:
        ranks = event_view(data, evs)
        for frac in (.2, .5, .8, .99):
            show_moment(data, evs, ranks, int(frac * (len(data["polls"]) - 1)), vals)
    if "E" in parts:
        novelty(data, evs)
    if "F" in parts:
        stopped(data, evs)
    if "G" in parts:
        wt = weighted(data, evs)
    if "H" in parts:
        hysteresis(data, tops)
    if "I" in parts:
        platforms(data, tops)
    if "L" in parts:
        memory(data, evs)
    if "M" in parts:
        blinks(data)
    if "N" in parts:
        focus(data, evs)
    if "O" in parts:
        scaled(data, evs)
    if "P" in parts:
        overlap(data, evs)
    if "K" in parts:
        timing(data, evs, wt if "G" in parts else {"surge": tops})


if __name__ == "__main__":
    main()
