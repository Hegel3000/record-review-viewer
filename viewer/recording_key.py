"""Normalised identity of a recording, for finding several reviews of the same release.

    recording_key("HYPERION", "CDA68394")        -> "cda68394"
    recording_key("Chandos", "CHAN 10 123 X")    -> "chan10123x"
    recording_key("", "430 286-2 DH 2 DDD")      -> "4302862dh2"

Catalogue numbers are compared without spaces, hyphens, dots and trailing format words (SACD, CD, DDD ...).
The label is not part of the key (it is spelled differently in every source), but numbers with only
digits and fewer than 4 characters are too weak to be a key and give "".
"""
import re
import unicodedata

FORMAT_WORDS = {"sacd", "cd", "cds", "dvd", "dvda", "bd", "blu", "ray", "ddd", "add", "aad", "dad", "mono", "stereo",
                "lp", "hybrid", "reissue", "download", "mins", "disc", "discs", "box", "set"}


def recording_key(label, number):
    text = unicodedata.normalize("NFKD", number or "").lower()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text)              # [76:00], (rec. 1998)
    tokens = [t for t in re.split(r"[\s/,;+&]+", text) if t and t not in FORMAT_WORDS]
    tokens = [t for t in tokens if re.search(r"\d", t) or len(t) <= 6]
    key = re.sub(r"[^a-z0-9]", "", "".join(tokens[:4]))
    if len(key) < 4 or not re.search(r"\d", key):
        return ""
    return key
