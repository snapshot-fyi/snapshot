"""Words never shown in the cloud, however big: slurs and the crudest profanity. The cloud is built from what people post
(Bluesky, Mastodon, YouTube titles), so one of these can trend, and a word cloud would print it in huge type with no
context. Only the word is hidden: its stories still count, and still show in other words' cards, as their sources wrote
them. Presentation, not scoring: nothing here changes a score, a memory or the rules version.

STEMS hide every word that starts with them (fucking, shitty); EXACT only the word itself, for ones that start other,
ordinary words (cock / cockpit, coon / coonhound). Hyphenated words are checked part by part.
"""
STEMS = ("fuck", "motherfuck", "shit", "cunt", "nigger", "nigga", "faggot", "retard", "tranny", "trannie", "kike",
         "wetback", "raghead", "towelhead", "whore", "wanker", "twat", "asshole", "pussies", "bullshit")
EXACT = {"fag", "fags", "spic", "spics", "chink", "chinks", "gook", "gooks", "dyke", "dykes", "beaner", "beaners",
         "coon", "coons", "slut", "sluts", "cock", "cocks", "pussy", "bitch", "bitches", "wank", "dickhead", "cum"}


def blocked(key: str) -> bool:
    """True if a word (its key or display label) must not be shown."""
    k = key.lower()
    return any(p in EXACT or p.startswith(STEMS) for p in [k, *k.replace("’", "'").split("-")] if p)
