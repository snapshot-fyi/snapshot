"""Words and headlines never shown: slurs, the crudest profanity, and porn. The cloud is built from what people post
(Lemmy, Bluesky, Mastodon, YouTube titles, Wikipedia's most-read pages), so one of these can trend, and the page would
print it in huge type, or list the headline in a card, with no context. A headline with a blocked word is left out
before scoring (`headline_blocked()`), so neither it nor its words reach the page; `blocked()` checks single words too.

STEMS hide every word that starts with them (fucking, shitty); EXACT only the word itself, for ones that start other,
ordinary words (cock / cockpit, coon / coonhound). Hyphenated words are checked part by part.
"""
STEMS = ("fuck", "motherfuck", "shit", "cunt", "nigger", "nigga", "faggot", "retard", "tranny", "trannie", "kike",
         "wetback", "raghead", "towelhead", "whore", "wanker", "twat", "asshole", "pussies", "bullshit",
         "porn", "xnxx", "xvideos", "xhamster", "pornhub", "redtube", "youporn", "brazzers", "hentai")
EXACT = {"fag", "fags", "spic", "spics", "chink", "chinks", "gook", "gooks", "dyke", "dykes", "beaner", "beaners",
         "coon", "coons", "slut", "sluts", "cock", "cocks", "pussy", "bitch", "bitches", "wank", "dickhead", "cum"}


def blocked(key: str) -> bool:
    """True if a word (its key or display label) must not be shown."""
    k = key.lower()
    return any(p in EXACT or p.startswith(STEMS) for p in [k, *k.replace("’", "'").split("-")] if p)


def headline_blocked(title: str) -> bool:
    """True if any word of a headline is blocked: the whole headline stays off the page."""
    import cloud
    return any(blocked(w) for w in cloud.tokenize(title))
