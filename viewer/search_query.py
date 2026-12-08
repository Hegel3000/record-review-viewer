"""Search syntax shared by the main search field of every collection.

    word        must appear (also inside longer words: "land" finds "Deutschland")
    +word       must appear (the same as a plain word)
    -word       must not appear
    "a b"       this exact string must appear, spaces included; also +"a b" and -"a b"

Straight and typographic quotes are accepted ("…", „…“, “…”, »…«, «…»). A quote that is not
closed runs to the end of the input. Matching ignores case, accents and ß/ss, like the rest of
the search: terms and texts are compared after fold() (which also collapses runs of whitespace).
"""
import re
import unicodedata

QUOTES = "\"“”„‟«»"
TERM = re.compile(r'([+\-]?)(?:[%s]([^%s]*)[%s]?|([^\s%s]+))' % ((re.escape(QUOTES),) * 4))
FIELD_BREAK = "\n"   # joins separately folded fields, so a quoted string cannot run from one field into the next


def fold(text):
    text = unicodedata.normalize("NFD", (text or "").lower())
    return " ".join(re.sub(r"[̀-ͯ]", "", text).replace("ß", "ss").split())


def fields(*values):
    """Fold several fields into one searchable text."""
    return FIELD_BREAK.join(fold(v) for v in values)


class Query:
    """Required and excluded terms of a search input (folded; a term may contain spaces)."""

    def __init__(self, text, limit=2000):
        self.required, self.excluded = [], []
        for sign, phrase, word in TERM.findall((text or "")[:limit]):
            if word in ("+", "-"):        # a sign on its own
                continue
            term = fold(phrase if phrase or not word else word)
            if not term:
                continue
            target = self.excluded if sign == "-" else self.required
            if term not in target:
                target.append(term)

    def __bool__(self):
        return bool(self.required or self.excluded)

    def key(self):
        return tuple(self.required), tuple(self.excluded)

    def matches(self, text):
        return all(t in text for t in self.required) and not any(t in text for t in self.excluded)
