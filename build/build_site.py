#!/usr/bin/env python3
"""Build the password-protected website of the record reviews (texts only: no covers, no PDFs).

    python3 build/build_site.py path/to/config.json OUTPUT_DIR

OUTPUT_DIR receives the viewer page and, in data/, the archive in encrypted pieces:
index.enc (strings, review numbers, facets), columns.enc (the search tables), one file per
200 review texts and one per 1000 reviews with their MusicBrainz match and related reviews (x<n>.enc). Each piece is gzip-compressed and encrypted with AES-256-GCM; the key is
derived from the password with PBKDF2-SHA256. Nothing readable is published.

The password comes from the RECORDS_SITE_PASSWORD environment variable, or is asked for without
echo (and must be typed twice).
"""
import argparse
import base64
import getpass
import gzip
import json
import os
import secrets
import shutil
import sys
import unicodedata
from array import array
from contextlib import ExitStack
from hashlib import pbkdf2_hmac
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "viewer" / "ui"
WEB = ROOT / "website"
sys.path.insert(0, str(ROOT / "viewer"))
from config import load_archive                                   # noqa: E402
from gramophone_archive import fold, issue_key, issue_label       # noqa: E402

ROUNDS = 600_000            # PBKDF2-SHA256 rounds; stored in data/key.json
MIN_PASSWORD = 12
CHUNK = 200                 # review texts per file
EXTRA_CHUNK = 1000          # reviews per file of MusicBrainz matches and related reviews
REVIEW_COLUMNS = ("title", "artists", "label", "issue", "catalogue_number", "author", "rating", "url", "date")
CREDIT_COLUMNS = ("composer", "composition", "artist", "instrument", "singing_role", "cd_title")
MAX_FILE = 95_000_000       # GitHub refuses files of 100 MB
MAX_SITE = 1_000_000_000    # GitHub Pages limit


class Table(dict):
    """Number every distinct string once; 0 is the empty string."""
    def __init__(self):
        super().__init__({"": 0})

    def __call__(self, value):
        return self.setdefault(value, len(self))


def password_from_user():
    password = os.environ.get("RECORDS_SITE_PASSWORD")
    if password is None:
        password = getpass.getpass("Website password: ")
        if password != getpass.getpass("Type it again: "):
            sys.exit("The two passwords differ.")
    password = unicodedata.normalize("NFC", password)
    if len(password) < MIN_PASSWORD:
        sys.exit(f"Use a password of at least {MIN_PASSWORD} characters.")
    return password


def as_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def little_endian(values):
    column = array("i", values)
    assert column.itemsize == 4
    if sys.byteorder == "big":
        column.byteswap()
    return column.tobytes()


def search_tables(archive, data):
    """The index (JSON) and the number columns (binary) that static-site.js searches."""
    text = Table()
    ids = data["order"]
    number = {rid: n for n, rid in enumerate(ids)}
    reviews = [data["reviews"][rid] for rid in ids]
    columns = {f"r_{f}": [text(r["row"][f]) for r in reviews] for f in REVIEW_COLUMNS}
    names = data["sources"]
    columns["r_source"] = [names.index(r["row"]["source"]) for r in reviews]
    columns["r_text"] = [int(archive.text_ok(r)) for r in reviews]

    orphans = {}                 # work credits whose review is not in the metadata
    groups = {}
    credit_review, credit_group = [], []
    values = {f: [] for f in CREDIT_COLUMNS}
    for credit in data["credits"]:
        row = credit["row"]
        rid = row["review_id"]
        n = number.get(rid)
        if n is None:
            n = len(ids) + orphans.setdefault(rid, len(orphans))
        credit_review.append(n)
        credit_group.append(groups.setdefault((rid, row["composer"], row["composition"]), len(groups)))
        for f in CREDIT_COLUMNS:
            values[f].append(text(row[f]))
    columns["c_review"], columns["c_group"] = credit_review, credit_group
    columns.update({f"c_{f}": values[f] for f in CREDIT_COLUMNS})

    strings = list(text)
    folded = [fold(s) for s in strings]
    rank = {f: n for n, f in enumerate(sorted(set(folded)))}          # "" is 0
    columns["s_rank"] = [rank[f] for f in folded]

    issues = {}
    for r in reviews:
        code = r["row"]["issue"]
        if code not in issues:
            issues[code] = [issue_label(code), issue_key(code), fold(issue_label(code))]

    layout, blob = {}, bytearray()
    for name, column in columns.items():
        layout[name] = [len(blob) // 4, len(column)]
        blob += little_endian(column)
    index = {
        "ids": ids, "orphans": list(orphans), "strings": strings,
        "folded": [0 if f == s else f for s, f in zip(strings, folded)],   # 0: same as the string
        "issues": issues, "sources": names, "main": archive.parts[0][0], "columns": layout,
        "facets": archive.facets(), "warnings": data["warnings"], "textCount": sum(columns["r_text"]),
        "chunk": CHUNK, "extraChunk": EXTRA_CHUNK, "groups": len(groups),
    }
    return index, bytes(blob)


def review_texts(archive, data):
    """Yield (number, list of paragraph lists or None) for every CHUNK reviews, in search order."""
    ids = data["order"]
    with ExitStack() as stack:
        streams = {}
        for start in range(0, len(ids), CHUNK):
            chunk = []
            for rid in ids[start:start + CHUNK]:
                review = data["reviews"][rid]
                if not archive.text_ok(review):
                    chunk.append(None)
                    continue
                part = review["part"]
                if part not in streams:
                    streams[part] = stack.enter_context(archive.body_stream(review))
                chunk.append(archive.read_body(streams[part], rid, review))
            yield start // CHUNK, chunk


def review_extras(archive, data):
    """Yield (number, list) for every EXTRA_CHUNK reviews, in search order. Each entry is None or
    {"m": MusicBrainz match, "r": [[review number, 0 = same catalogue number / 1 = same MusicBrainz release group]]}."""
    ids = data["order"]
    number = {rid: n for n, rid in enumerate(ids)}
    matches = archive.musicbrainz(data)[0]
    for start in range(0, len(ids), EXTRA_CHUNK):
        chunk = []
        for rid in ids[start:start + EXTRA_CHUNK]:
            entry = {}
            if rid in matches:
                entry["m"] = matches[rid]
            related = [[number[o["id"]], int(o["via"] == "musicbrainz")]
                       for o in archive.related_reviews(data, rid, data["reviews"][rid]) if o["id"] in number]
            if related:
                entry["r"] = related
            chunk.append(entry or None)
        yield start // EXTRA_CHUNK, chunk


def write_page(out, title):
    """index.html is the viewer's own page, with relative addresses and the password window added."""
    page = (UI / "gramophone.html").read_text(encoding="utf-8")
    gate = (WEB / "gate.html").read_text(encoding="utf-8")

    def swap(old, new):
        nonlocal page
        if old not in page:
            sys.exit(f"viewer/ui/gramophone.html changed: {old!r} not found")
        page = page.replace(old, new)

    swap(" · Content viewer</title>", "</title>\n<meta name=\"robots\" content=\"noindex\">")
    swap('href="/favicon.svg"', 'href="assets/favicon.svg"')
    swap('href="/apple-touch-icon.png"', 'href="assets/apple-touch-icon.png"')
    swap('href="/assets/library.css">',
         'href="assets/library.css">\n<link rel="stylesheet" href="assets/static.css">')
    swap('<script defer src="/assets/gramophone.js">',
         '<script defer src="assets/static-site.js"></script>\n<script defer src="assets/gramophone.js">')
    swap('<body class="gramophone-reader">', '<body class="gramophone-reader">\n' + gate.replace("{title}", title))
    page = page.replace('"/assets/', '"assets/')
    (out / "index.html").write_text(page, encoding="utf-8")

    assets = out / "assets"
    assets.mkdir()
    for name in ("gramophone.js", "source-toggles.js", "dialogs.js", "fonts-pref.js", "fonts.css", "palettes.css",
                 "favicon.svg", "apple-touch-icon.png"):
        shutil.copyfile(UI / name, assets / name)
    css = (UI / "library.css").read_text(encoding="utf-8").replace('url("/assets/', 'url("')
    (assets / "library.css").write_text(css, encoding="utf-8")
    for name in ("static-site.js", "static.css"):
        shutil.copyfile(WEB / name, assets / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("config", type=Path, help="JSON file naming the archive")
    parser.add_argument("output", type=Path, help="folder for the website (a previous build there is replaced)")
    args = parser.parse_args()

    out = args.output.expanduser().resolve()
    if out.exists() and any(out.iterdir()) and not (out / "data" / "key.json").is_file():
        sys.exit(f"{out} is not empty and is not an earlier build; choose another folder.")
    password = password_from_user()

    archive, title = load_archive(args.config)
    print("Reading the archive …", flush=True)
    data = archive.load()

    out.mkdir(parents=True, exist_ok=True)
    for old in out.iterdir():            # replace the previous build, keep .git
        if old.name != ".git":
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    write_page(out, title)
    (out / ".nojekyll").write_bytes(b"")

    salt = secrets.token_bytes(16)
    build = secrets.token_hex(6)         # new addresses each time, so browsers do not mix builds
    key = AESGCM(pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ROUNDS, dklen=32))
    folder = out / "data" / build
    folder.mkdir(parents=True)

    def write(name, plain):
        nonce = secrets.token_bytes(12)
        blob = nonce + key.encrypt(nonce, gzip.compress(plain, 6), name.encode())
        if len(blob) > MAX_FILE:
            sys.exit(f"{name} would be {len(blob) / 1e6:.0f} MB, too large for GitHub.")
        (folder / name).write_bytes(blob)
        return len(blob)

    print("Writing the search tables …", flush=True)
    index, columns = search_tables(archive, data)
    sizes = {"index.enc": write("index.enc", as_json(index)), "columns.enc": write("columns.enc", columns)}
    del index, columns
    print("Writing the review texts …", flush=True)
    total = sum(sizes.values())
    for n, chunk in review_texts(archive, data):
        total += write(f"t{n}.enc", as_json(chunk))
    print("Writing the MusicBrainz matches and related reviews …", flush=True)
    for n, chunk in review_extras(archive, data):
        total += write(f"x{n}.enc", as_json(chunk))
    (out / "data" / "key.json").write_text(json.dumps(
        {"format": 1, "rounds": ROUNDS, "salt": base64.b64encode(salt).decode(), "build": build,
         "download": sum(sizes.values())}), encoding="utf-8")

    if total > MAX_SITE:
        sys.exit(f"The encrypted archive is {total / 1e6:.0f} MB, over the GitHub Pages limit of 1 GB.")
    print(f"{len(data['order'])} reviews, {len(data['credits'])} work/artist entries")
    for name, size in sizes.items():
        print(f"  {name}: {size / 1e6:.1f} MB")
    print(f"  all files: {total / 1e6:.0f} MB\nwebsite written to {out}")


if __name__ == "__main__":
    main()
