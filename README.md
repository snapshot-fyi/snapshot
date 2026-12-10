# Snapshot

A live word cloud of what the internet is talking about right now: **[snapshot.fyi](https://snapshot.fyi)**

Every minute, Snapshot reads the trending lists of ten sources (Hacker News, Reddit, X, Google Trends,
Google News, YouTube, Twitch, Mastodon, Bluesky and Lemmy) and looks for words that keep coming up
across separate stories.

## Reading the cloud

- **Size:** how far a word is above its usual level.
- **Shade:** the strongest words are still climbing; faded ones have leveled off.
- **Orange tint:** the biggest movers of the last 15 minutes.
- **Click a word** to see the headlines behind it. **Start typing** to find a word.

## Running it

You need Python 3. Nothing else is required.

```sh
python3 server.py
```

Then open http://127.0.0.1:8765. The first cloud appears after the first poll, about a minute in.

Optional extras:

- `pip install -r requirements.txt && python3 embed.py --fetch` groups headlines into events
  (and draws the link-preview image).
- Reddit, X, YouTube and Twitch need API keys (`REDDIT_CLIENT_ID`, `X_BEARER_TOKEN`, `YOUTUBE_API_KEY`,
  `TWITCH_CLIENT_ID`, ...). A source without its keys is simply left out.

Run the tests with `python3 -m unittest discover tests`.

## How it works

`server.py` polls the sources and builds the cloud, `cloud.py` scores the words, and `index.html`
is the whole frontend, with no build step. [`CLAUDE.md`](CLAUDE.md) has the full tour of every file,
and [`PLAN.md`](PLAN.md) the roadmap.

## License

[MIT](LICENSE). The Inter Tight font in `fonts/` keeps its own [OFL](fonts/OFL.txt) license.
