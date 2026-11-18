"""The page itself, in a real browser: drawing, refresh, cards, taps on a phone, the theme, the controls hiding when
left alone. Run: python3 -m unittest tests.test_page

Needs Playwright (requirements-dev.txt) and Google Chrome installed; the whole module skips without them. It drives the
system Chrome (channel "chrome"), so no browser download is needed. The server runs on a free port with a hand-built
snapshot and no poller; Google Fonts requests are blocked so the page draws at once with its fallback font.
"""
import copy, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import analytics, server

try:
    from playwright.sync_api import sync_playwright
except ImportError:   # pragma: no cover - depends on the machine
    sync_playwright = None

T0 = 1_700_000_000_000


def story(n, source, event):
    return {"title": f"Story {n}", "url": f"https://example.com/{n}", "source": source, "meta": "", "ts": T0 / 1000 - 600,
            "event": event, "pull": 1.0, "fresh": 0.0, "recent": 0.5, "new": False}


def word(key, items, surge, fresh=0.0):
    return {"key": key, "label": key, "score": surge, "surge": surge, "fresh": fresh, "recent": 0.5,
            "sources": ["hn", "rd"], "items": [[i, 1.0] for i in items]}


# three stories: apple, banana and cherry share stories 0-1, delta and echo share 2-3, foxtrot and golf 4-5. So a
# focus on apple lights banana and cherry and leaves the others unlit.
SNAP = {
    "updated": T0,
    "sources": [{"id": "hn", "name": "Hacker News", "status": "ok", "why": ""},
                {"id": "rd", "name": "Reddit", "status": "ok", "why": ""}],
    "stories": [story(0, "hn", 1), story(1, "rd", 1), story(2, "hn", 2), story(3, "rd", 2), story(4, "hn", 3),
                story(5, "rd", 3)],
    "words": [word("apple", [0, 1], 9), word("banana", [0, 1], 6), word("cherry", [0, 1], 4), word("delta", [2, 3], 8),
              word("echo", [2, 3], 5), word("foxtrot", [4, 5], 7), word("golf", [4, 5], 3)],
    "events": [],
}


@unittest.skipIf(sync_playwright is None, "playwright not installed (pip install -r requirements-dev.txt)")
class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cwd = os.getcwd()
        os.chdir(os.path.join(os.path.dirname(__file__), ".."))   # it serves index.html from where it runs
        cls.real = server._snapshot
        cls.tmp = tempfile.TemporaryDirectory()
        server._analytics = analytics.Analytics(os.path.join(cls.tmp.name, "analytics.db"))   # the page's beacons land here
        server._snapshot = copy.deepcopy(SNAP)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("Quiet", (server.Handler,), {"log_message": lambda *a: None}))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}/"
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch(channel="chrome")
        except Exception as e:   # pragma: no cover - no Chrome on this machine
            cls.pw.stop()
            cls.tearDownServer()
            raise unittest.SkipTest(f"Chrome not available: {e}")

    @classmethod
    def tearDownServer(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server._snapshot = cls.real
        server._analytics = None
        cls.tmp.cleanup()
        os.chdir(cls.cwd)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tearDownServer()

    def setUp(self):
        server._snapshot = copy.deepcopy(SNAP)

    def open(self, **ctx):
        context = self.browser.new_context(**ctx)
        self.addCleanup(context.close)
        context.route("**/fonts.{googleapis,gstatic}.com/**", lambda route: route.abort())
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, [], "errors on the page"))
        page.goto(self.base)
        page.wait_for_function("document.querySelectorAll('#layer .word').length === 7")
        return page

    def word(self, page, key):
        return page.locator("#layer .word", has_text=key)

    def state(self, page):
        """What is lit: whether the cloud is focused, which words are related, which one has its card open."""
        return page.evaluate("""() => ({
            focus: document.getElementById('cloud').classList.contains('focus'),
            rel: [...document.querySelectorAll('#layer .word.rel')].map(w => w.textContent).sort(),
            open: [...document.querySelectorAll('#layer .word[aria-expanded="true"]')].map(w => w.textContent),
            card: !document.getElementById('pop').hidden,
        })""")

    def test_the_page_draws_every_word_and_says_it_is_live(self):
        page = self.open()
        labels = sorted(page.locator("#layer .word").all_text_contents())
        self.assertEqual(labels, sorted(w["key"] for w in SNAP["words"]))
        self.assertTrue(page.locator("#msg").is_hidden())
        self.assertIn("live", page.get_attribute("#status", "class"))
        # bigger surge, bigger word
        size = lambda k: float(self.word(page, k).evaluate("e => parseFloat(e.style.fontSize)"))
        self.assertGreater(size("apple"), size("golf"))

    def test_a_newer_cloud_is_picked_up_and_its_words_move_to_a_fresh_packing(self):
        page = self.open()
        page.evaluate("() => { window.oldApple = WORDS.get('apple'); }")
        newer = copy.deepcopy(SNAP)
        newer["updated"] = T0 + 60_000
        newer["words"][1]["surge"] = newer["words"][1]["score"] = 7   # banana grows a little
        newer["words"].append(word("hotel", [4, 5], 2))
        server._snapshot = newer
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")   # coming back to the page checks at once
        page.wait_for_function("document.querySelectorAll('#layer .word').length === 8")
        self.assertEqual(sorted(page.locator("#layer .word").all_text_contents()), sorted([*(w["key"] for w in SNAP["words"]), "hotel"]))
        # a word in both clouds is the same button, moved; once the move is over, nothing is left mid-way
        self.assertTrue(page.evaluate("WORDS.get('apple') === window.oldApple"))
        page.wait_for_function("[...document.querySelectorAll('#layer .word')].every(w => !w.getAnimations().some(a => a.playState === 'running'))", timeout=3000)
        self.assertEqual(page.evaluate("getComputedStyle(WORDS.get('hotel')).opacity"), "1")
        # nothing newer: the page keeps what it has (204) and doesn't redraw
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(200)
        self.assertEqual(page.evaluate("updated"), T0 + 60_000)

    def test_a_restart_keeps_the_cloud_and_the_page_carries_on_without_redrawing(self):
        page = self.open()
        page.evaluate("() => { window.oldApple = WORDS.get('apple'); }")
        gone = lambda route: route.abort()   # the few seconds of a deploy with no server
        page.context.route("**/api/cloud*", gone)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("document.getElementById('status').classList.contains('down')")
        self.assertEqual(page.locator("#layer .word").count(), 7)   # the cloud stays
        self.word(page, "apple").click()                             # and its cards still date their stories
        self.assertIn("10m", page.locator("#pop").inner_text())
        page.keyboard.press("Escape")
        # back, serving the cloud it saved: the page asks with its cloud's time, gets nothing, and redraws nothing
        page.context.unroute("**/api/cloud*", gone)
        server._snapshot = {**copy.deepcopy(SNAP), "restored": True}
        answers = []
        page.on("response", lambda r: answers.append((r.url, r.status)) if "/api/cloud" in r.url else None)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("document.getElementById('status').classList.contains('live')")
        self.assertEqual(answers, [(f"{self.base}api/cloud?since={T0}", 204)])
        self.assertTrue(page.evaluate("WORDS.get('apple') === window.oldApple"))

    def test_a_cloud_from_before_a_restart_says_so_until_a_fresh_one_arrives(self):
        server._snapshot = {**copy.deepcopy(SNAP), "restored": True}
        page = self.open()
        self.assertNotIn("live", page.get_attribute("#status", "class"))
        self.assertTrue(page.get_attribute("#status", "title").startswith("Restarting · updated"))
        newer = copy.deepcopy(SNAP)
        newer["updated"] = T0 + 60_000
        server._snapshot = newer   # the restarted server's first poll
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("document.getElementById('status').classList.contains('live')")
        self.assertTrue(page.get_attribute("#status", "title").startswith("Live · updated"))

    def test_a_check_that_never_answers_gives_way_to_the_next(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        context.route("**/fonts.{googleapis,gstatic}.com/**", lambda route: route.abort())
        with open("index.html") as f:   # its 15s limit, cut to 0.3s so the test needn't wait
            html = f.read().replace("AbortSignal.timeout(15000)", "AbortSignal.timeout(300)")
        self.assertIn("AbortSignal.timeout(300)", html)
        context.route(self.base, lambda route: route.fulfill(body=html, content_type="text/html"))
        held, asked = [], []

        def cloud(route):
            asked.append(route.request.url)
            if "since=" in route.request.url and not held:
                held.append(route)   # never answered: a connection dropped mid-check
            else:
                route.continue_()
        context.route("**/api/cloud*", cloud)
        page = context.new_page()
        page.goto(self.base)
        page.wait_for_function("document.querySelectorAll('#layer .word').length === 7")
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")   # the check that hangs
        page.wait_for_function("checking")
        page.wait_for_function("!checking", timeout=3000)                          # given up after its limit
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("!checking")
        self.assertEqual(len(held), 1)
        self.assertEqual(len(asked), 3)   # the load, the one that hung, and the next

    def test_a_big_word_that_arrives_later_doesnt_cover_smaller_ones(self):
        page = self.open()
        newer = copy.deepcopy(SNAP)
        newer["updated"] = T0 + 60_000
        newer["words"].append(word("hotel", [4, 5], 20))   # the biggest, added after the others are on the page
        server._snapshot = newer
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("document.querySelectorAll('#layer .word').length === 8")
        page.wait_for_function("[...document.querySelectorAll('#layer .word')].every(w => !w.getAnimations().some(a => a.playState === 'running'))", timeout=3000)
        # smaller words lie above bigger ones, so one tucked into a bigger word's line can still be pointed at
        order = page.evaluate("""[...document.querySelectorAll('#layer .word')]
            .map(w => [parseFloat(w.style.fontSize), +w.style.zIndex]).sort((a, b) => a[0] - b[0])""")
        self.assertEqual([z for _, z in order], sorted((z for _, z in order), reverse=True))
        # and every word is the one under the middle of its own letters
        blocked = page.evaluate("""[...document.querySelectorAll('#layer .word')].filter(el => {
            const k = el._ink, b = el.getBoundingClientRect();
            return k.runs.some(r => document.elementFromPoint(b.left + (k.x0 + r.x + r.w / 2 - k.mx) * fit,
                                                              b.top + (k.y0 + r.y + r.h / 2 - k.my) * fit)?.closest('.word') !== el);
        }).map(el => el.textContent)""")
        self.assertEqual(blocked, [])

    def test_a_visit_a_card_and_a_click_through_are_counted(self):
        server._analytics.db.execute("DELETE FROM hits")
        page = self.open(user_agent="Mozilla/5.0 (X11; Linux x86_64) Chrome/157.0 Safari/537.36")   # headless is a bot
        page.context.route(lambda url: not url.startswith(self.base), lambda route: route.abort())
        self.word(page, "apple").click()
        page.wait_for_selector("#pop:not([hidden])")
        page.locator("#pop li a").first.click()
        kinds = lambda: [(k, d) for k, d in server._analytics.db.execute("SELECT kind, detail FROM hits ORDER BY t")]
        for _ in range(50):
            if len(kinds()) >= 3:
                break
            page.wait_for_timeout(50)
        self.assertEqual(kinds(), [("view", ""), ("card", "apple"), ("out", SNAP["stories"][0]["source"])])

    def test_a_card_opens_on_click_and_closes_every_way(self):
        page = self.open()
        closers = {
            "its ×": lambda: page.click("#pop .x"),
            "Escape": lambda: page.keyboard.press("Escape"),
            "a click elsewhere": lambda: page.mouse.click(5, page.viewport_size["height"] - 5),
            "the back button": lambda: page.go_back(),
        }
        for how, close in closers.items():
            with self.subTest(how):
                self.word(page, "apple").click()
                page.wait_for_selector("#pop:not([hidden])")
                self.assertEqual(page.locator("#pop .ph b").text_content(), "apple")
                self.assertEqual(page.locator("#pop li").count(), 2)
                self.assertEqual(self.state(page)["rel"], ["apple", "banana", "cherry"])
                close()
                page.wait_for_selector("#pop", state="hidden")
                page.mouse.move(5, 5)   # off the word, so its hover highlight goes too
                page.wait_for_function("!document.getElementById('cloud').classList.contains('focus')")
                self.assertEqual(self.state(page)["open"], [])
        # closing it took its history entry back: back from here leaves the page, not into a closed card
        self.assertFalse(page.evaluate("cardEntry"))

    def test_a_story_back_or_updated_leads_with_that_and_says_when_it_first_appeared(self):
        now = T0 / 1000
        server._snapshot["stories"][0].update(ts=now - 9 * 3600, back=now - 720)          # back on its list 12m ago
        server._snapshot["stories"][1].update(ts=now - 1200, first=now - 7 * 3600, new=True)   # its outlet updated it
        server._snapshot["stories"][2].update(ts=now - 3 * 3600, first=now - 7 * 3600, back=now - 2 * 3600)
        page = self.open()
        lines = lambda: [(li.locator("small").text_content(), li.locator("small i").first.get_attribute("class"))
                         for li in page.locator("#pop li").all()]
        self.word(page, "apple").click()
        page.wait_for_selector("#pop:not([hidden])")
        self.assertEqual(sorted(lines()), [("Hacker News · back 12m ago · first 9h ago", "new"),
                                           ("Reddit · updated 20m ago · first 7h ago", "new")])
        page.click("#pop .x")
        self.word(page, "delta").click()   # the later of the two leads; and a cloud saved before shows just the age
        page.wait_for_selector("#pop:not([hidden])")
        self.assertEqual(sorted(lines()), [("Hacker News · back 2h ago · first 7h ago", None),
                                           ("Reddit · 10m", None)])
        page.click("#pop .x")
        server._snapshot["stories"][2].update(back=now - 5 * 3600)   # back first, updated since: the update leads
        page.reload()
        page.wait_for_selector("#layer .word")
        self.word(page, "delta").click()
        page.wait_for_selector("#pop:not([hidden])")
        self.assertIn(("Hacker News · updated 3h ago · first 7h ago", None), lines())

    def test_typing_finds_words_and_marks_the_letters(self):
        page = self.open()
        page.keyboard.type("ch")   # just typing starts a find
        self.assertTrue(page.locator("#find").is_visible())
        self.assertEqual(page.input_value("#find"), "ch")
        self.assertEqual(self.state(page)["rel"], ["cherry", "echo"])
        self.assertTrue(self.state(page)["focus"])
        self.assertEqual(sorted(page.locator("#layer .word .hit").all_text_contents()), ["ch", "ch"])
        page.keyboard.press("Escape")   # cancels: back to the plain cloud
        self.assertTrue(page.locator("#find").is_hidden())
        self.assertEqual(self.state(page), {"focus": False, "rel": [], "open": [], "card": False})
        self.assertEqual(page.locator("#layer .word .hit").count(), 0)
        page.keyboard.press("Control+f")   # Ctrl+F opens it empty, with everything dimmed
        self.assertTrue(page.locator("#find").is_visible())
        self.assertEqual(self.state(page)["rel"], [])
        self.assertTrue(self.state(page)["focus"])
        page.keyboard.type("fox")
        page.keyboard.press("Enter")   # the biggest match's card
        self.assertTrue(page.locator("#find").is_hidden())
        self.assertEqual(self.state(page)["open"], ["foxtrot"])
        self.assertTrue(self.state(page)["card"])

    def test_on_a_phone_taps_light_open_and_clear(self):
        page = self.open(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        color = lambda k: self.word(page, k).evaluate("e => getComputedStyle(e).color")
        # first tap: lights the word and its related ones, no card
        self.word(page, "apple").tap()
        self.assertEqual(self.state(page), {"focus": True, "rel": ["apple", "banana", "cherry"], "open": [], "card": False})
        # a tap on a lit one opens its card
        self.word(page, "banana").tap()
        page.wait_for_selector("#pop:not([hidden])")
        self.assertEqual(self.state(page)["open"], ["banana"])
        # a tap on an unlit word clears everything, and that word doesn't stay dark (one the card doesn't cover: where
        # each word lands depends on the packing)
        free = page.evaluate("""() => { const p = document.getElementById('pop').getBoundingClientRect();
            return ['delta', 'echo', 'foxtrot', 'golf'].find(k => { const r = WORDS.get(k).getBoundingClientRect();
                return r.right < p.left || r.left > p.right || r.bottom < p.top || r.top > p.bottom; }); }""")
        plain = color(free)
        self.word(page, free).tap()
        page.wait_for_selector("#pop", state="hidden")
        s = self.state(page)
        self.assertEqual((s["focus"], s["open"], s["card"]), (False, [], False))
        page.wait_for_timeout(250)   # past the color transition
        self.assertEqual(color(free), plain)
        # with only a highlight (no card), a tap on an unlit word clears it too
        self.word(page, "apple").tap()
        self.word(page, "foxtrot").tap()
        self.assertFalse(self.state(page)["focus"])
        self.assertFalse(self.state(page)["card"])

    # ---- a screen left showing the cloud: the controls fade after a quiet spell (a minute, cut short here)
    QUIET = "document.documentElement.classList.contains('quiet')"

    def quiet_after(self, page, ms=150):
        """The quiet spell cut from a minute to `ms`, counted from now."""
        page.evaluate(f"QUIET = {ms}; wake()")

    def seen(self, page):
        """How much of each control shows: 1 in full, 0 not at all (its opacity times its parents')."""
        return page.evaluate("""() => Object.fromEntries(Object.entries({ ring: '#status .ring', name: '#status h1',
            theme: '#theme-btn', info: '#info-btn' }).map(([k, s]) => {
                let o = 1;
                for (let el = document.querySelector(s); el; el = el.parentElement) o *= +getComputedStyle(el).opacity;
                return [k, o];
            }))""")

    def test_left_alone_the_controls_fade_and_the_pointer_hides_until_any_input(self):
        page = self.open(reduced_motion="reduce")   # no fade: hidden and shown at once
        self.assertEqual(page.evaluate("getComputedStyle(document.getElementById('info-btn')).transitionDuration"), "0s")
        box = self.word(page, "apple").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)   # a mouse left resting on a word, its related words lit
        self.assertEqual(self.state(page)["rel"], ["apple", "banana", "cherry"])
        spots = page.evaluate("[...WORDS.values()].map(w => JSON.stringify(w.getBoundingClientRect()))")
        self.quiet_after(page)
        page.wait_for_function(self.QUIET)
        self.assertEqual(self.seen(page), {"ring": 0, "name": 0, "theme": 0, "info": 0})
        self.assertEqual(page.evaluate("getComputedStyle(WORDS.get('apple')).cursor"), "none")
        # just the cloud, where it was and unlit; the hidden pointer points at nothing, so words moving under it stay unlit
        self.assertEqual(page.evaluate("[...WORDS.values()].map(w => JSON.stringify(w.getBoundingClientRect()))"), spots)
        self.assertFalse(self.state(page)["focus"])
        self.assertEqual(page.evaluate(f"document.elementFromPoint({x}, {y}).tagName"), "HTML")
        wakers = {
            "a mouse move": lambda: page.mouse.move(x + 2, y),
            "a key": lambda: page.keyboard.press("Shift"),
            "a scroll": lambda: page.mouse.wheel(0, 120),
            "a click": lambda: page.mouse.click(x + 4, y),   # where the mouse already is: a click that moves it wakes it first
        }
        for how, wake in wakers.items():
            with self.subTest(how):
                self.quiet_after(page)
                page.wait_for_function(self.QUIET)
                page.evaluate("QUIET = 60000")   # once shown, they stay for the checks
                wake()
                page.wait_for_function(f"!{self.QUIET}")
                self.assertEqual(self.seen(page), {"ring": 1, "name": 1, "theme": 1, "info": 1})
                self.assertFalse(self.state(page)["card"])   # a click on a word it couldn't see only wakes the page
                if how == "a mouse move":   # and the mouse points again
                    page.mouse.move(x + 4, y)
                    self.assertEqual(self.state(page)["rel"], ["apple", "banana", "cherry"])

    def test_the_controls_stay_while_a_card_the_info_panel_or_the_find_box_is_open_or_the_keyboard_is_on_them(self):
        page = self.open(reduced_motion="reduce")
        busy = {   # each: how it starts, how it ends
            "the keyboard on the theme toggle": (lambda: page.keyboard.press("Tab"),
                                                 lambda: page.mouse.click(5, page.viewport_size["height"] - 5)),
            "a card": (lambda: self.word(page, "apple").click(), lambda: page.keyboard.press("Escape")),
            # left with Escape, the clicked info button counts as keyboard-focused for Chrome: that mustn't hold them up
            "the info panel": (lambda: page.click("#info-btn"), lambda: page.keyboard.press("Escape")),
            "the find box": (lambda: page.keyboard.type("ch"), lambda: page.keyboard.press("Escape")),
        }
        for what, (start, end) in busy.items():
            with self.subTest(what):
                page.evaluate("QUIET = 60000; wake()")
                start()
                self.quiet_after(page)
                page.wait_for_timeout(500)   # three quiet spells and more
                self.assertFalse(page.evaluate(self.QUIET))
                end()
                page.wait_for_function(self.QUIET)
        self.assertEqual(self.state(page), {"focus": False, "rel": [], "open": [], "card": False})

    def test_while_the_server_cant_be_reached_or_is_restarting_the_ring_stays(self):
        for state in ("unreachable", "restarting"):
            with self.subTest(state):
                server._snapshot = {**copy.deepcopy(SNAP), "restored": state == "restarting"}
                page = self.open(reduced_motion="reduce")
                gone = lambda route: route.abort()
                if state == "unreachable":
                    page.context.route("**/api/cloud*", gone)
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                    page.wait_for_function("document.getElementById('status').classList.contains('down')")
                self.quiet_after(page)
                page.wait_for_function(self.QUIET)
                self.assertEqual(self.seen(page), {"ring": 1, "name": 0, "theme": 0, "info": 0})
                # live again (no input): the ring goes too
                if state == "unreachable":
                    page.context.unroute("**/api/cloud*", gone)
                else:
                    server._snapshot = {**copy.deepcopy(SNAP), "updated": T0 + 60_000}
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.wait_for_function("document.getElementById('status').classList.contains('live')")
                self.assertTrue(page.evaluate(self.QUIET))
                self.assertEqual(self.seen(page)["ring"], 0)

    def test_on_a_phone_a_tap_brings_the_controls_back_and_does_what_it_always_does(self):
        page = self.open(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        self.quiet_after(page)
        page.wait_for_function(self.QUIET)
        # they fade out slowly (and come back quickly)
        fade = "getComputedStyle(document.getElementById('info-btn')).transitionDuration"
        self.assertEqual(page.evaluate(fade).split(",")[0], "1.5s")
        self.word(page, "apple").tap()
        self.assertFalse(page.evaluate(self.QUIET))
        self.assertEqual(page.evaluate(fade).split(",")[0], "0.3s")
        self.assertEqual(self.state(page)["rel"], ["apple", "banana", "cherry"])
        self.quiet_after(page)   # going quiet lets the tapped word go, so it can't hold back new clouds on a wall
        page.wait_for_function(self.QUIET)
        self.assertFalse(self.state(page)["focus"])   # the cloud shows plain
        self.assertIsNone(page.evaluate("touched"))   # and nothing holds back the next cloud

    def test_the_theme_toggle_switches_and_is_remembered(self):
        page = self.open(color_scheme="light")
        dark = lambda: page.evaluate("document.documentElement.classList.contains('is-dark')")
        self.assertFalse(dark())
        page.click("#theme-btn")
        self.assertTrue(dark())
        self.assertEqual(page.get_attribute("#theme-btn", "aria-pressed"), "true")
        page.reload()
        page.wait_for_selector("#layer .word")
        self.assertTrue(dark())
        page.click("#theme-btn")
        self.assertFalse(dark())


if __name__ == "__main__":
    unittest.main()
