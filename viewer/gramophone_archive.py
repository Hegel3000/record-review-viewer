"""Read, search and export the Gramophone XML archive made by gramophone_to_xml.py.

metadata.xml  <gramophone_metadata generation=…><review id=…>…<body status=… offset=… length=…/></review>
works.xml     <gramophone_work_credits generation=…><credit id=… review_id=…>…</credit>
bodies.xml    <gramophone_bodies generation=…><body review_id=…><html>escaped fragment</html></body>

Further sources (e.g. BBC Music Magazine) use the same three files in their own folder; the
archive merges them and marks every review with its source name.

Review bodies are read by byte range, one at a time; the archive text is never
loaded into memory as a whole.
"""
from contextlib import ExitStack, contextmanager
import gc
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
from threading import Lock, RLock, Thread

from lxml import etree as XML, html as LH

from search_query import FIELD_BREAK, Query
from nyrb_epub import CONTAINER, DC, EPUB, LANG, OPF, add_body, safe_link, sub, xhtml_page, xml_bytes

REVIEW_FIELDS = ("html_file", "title", "artists", "label", "issue", "catalogue_number", "author")
EXTRA_FIELDS = ("rating", "url", "date")        # optional, written by importers of other magazines
CREDIT_FIELDS = ("html_file", "composer", "composition", "artist", "instrument", "singing_role", "cd_title")
CD_FILTERS = ("title", "artists", "label", "author", "catalogue_number")
WORK_FILTERS = ("composer", "composition", "artist", "instrument", "singing_role", "cd_title")
CD_SORTS = ("issue", "title", "artists", "label", "author", "catalogue_number")
WORK_SORTS = ("composer", "composition", "cd_title", "issue")
MAX_BODY = 32 * 1024 * 1024
MONTHS = ("January February March April May June July August September October November December").split()
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
               ".gif": "image/gif", ".avif": "image/avif"}
THUMB_SIZE = 240          # pixels, longest side (shown at about 5.5rem, sharp on high-DPI screens)
SAFE_PARSER = dict(resolve_entities=False, load_dtd=False, no_network=True)
BREAKS = re.compile(r"(?:\s*<br\s*/?>\s*){2,}", re.I)
PARAGRAPH = re.compile(r"</?p[\s>]", re.I)
STYLE = """body{font-family:serif;line-height:1.55}
p{margin:.7em 0} h1{line-height:1.2;margin:.2em 0 .3em} .artists{font-weight:bold}
.metadata{margin-bottom:1.4em;border-bottom:1px solid;padding-bottom:.7em}
.facts,.works{font-size:.92em} .works{padding-left:1.2em} .works li{margin:.25em 0}
.plain,pre{white-space:pre-wrap} a{overflow-wrap:anywhere}"""


def fold(text):
    text = unicodedata.normalize("NFD", (text or "").lower())
    return " ".join(re.sub(r"[\u0300-\u036f]", "", text).replace("ß", "ss").split())


AWARDS = 13   # the yearly Awards issue, published between the October and November issues


def full_year(digits):
    """'2026' → 2026; two digits → 20yy, or 19yy if that would lie in the future ('78' → 1978, '23' → 2023)."""
    year = int(digits)
    if len(digits) == 2:
        year += 2000 if year <= date.today().year % 100 + 1 else 1900
    return year


def normalize_issue(code):
    """Canonical issue code 'YYYY-MM', with 'YYYY-13' for the Awards issue.

    Accepts the spellings found in the archive and on gramophone.co.uk, e.g. '2026-13', 'AW2026',
    'AW/2026', '26AW', 'Awards 2026', '08/78', '12/2023', 'March 2025'. Anything else is returned unchanged.
    """
    text = " ".join((code or "").split())
    match = re.fullmatch(r"(\d{4})-(\d{1,2})", text)
    if match and 1 <= int(match.group(2)) <= AWARDS:
        return f"{match.group(1)}-{int(match.group(2)):02d}"
    match = (re.fullmatch(r"(?i)aw(?:ards?)?(?:\s+issue)?\W*(\d{4}|\d{2})", text)
             or re.fullmatch(r"(?i)(\d{4}|\d{2})\W*aw(?:ards?)?(?:\s+issue)?", text)
             or re.search(r"(?i)\bawards?\b\D*(\d{4})", text) or re.search(r"(?i)(\d{4})\D*\bawards?\b", text))
    if match:
        return f"{full_year(match.group(1))}-{AWARDS}"
    match = re.fullmatch(r"(\d{1,2})\s*/\s*(\d{4}|\d{2})", text)
    if match and 1 <= int(match.group(1)) <= 12:
        return f"{full_year(match.group(2))}-{int(match.group(1)):02d}"
    match = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{4})", text)
    if match:
        names = [m.casefold() for m in MONTHS]
        word = match.group(1).casefold()
        found = [i for i, m in enumerate(names, 1) if m == word or len(word) >= 3 and m.startswith(word)]
        if len(found) == 1:
            return f"{match.group(2)}-{found[0]:02d}"
    return code or ""


def issue_key(code):
    """Sort key for a canonical issue code: the Awards issue comes after October, before November."""
    if re.fullmatch(r"\d{4}-\d{2}", code or "") and code.endswith(f"-{AWARDS}"):
        return code[:5] + "10a"   # '2026-10' < '2026-10a' < '2026-11'
    return code or ""


def issue_label(code):
    match = re.fullmatch(r"(\d{4})-(\d{2})", code or "")
    if not match:
        return code or ""
    year, number = match.group(1), int(match.group(2))
    if number == AWARDS:
        return f"Awards {year}"
    return f"{MONTHS[number - 1]} {year}" if 1 <= number <= 12 else f"{year}, issue {number:02d}"


def year_range(value):
    """'2003' → (2003, 2003); '2020-2022' or '2020-22' → (2020, 2022); '1998-02' → (1998, 2002); else None."""
    match = re.fullmatch(r"\s*(\d{4})\s*(?:[-–—/]\s*(\d{4}|\d{2})\s*)?", value or "")
    if not match:
        return None
    start = int(match.group(1))
    end = match.group(2)
    if end is None:
        return start, start
    if len(end) == 2:
        end = start // 100 * 100 + int(end)
        if end < start:
            end += 100
    return tuple(sorted((start, int(end))))


def issue_filter(value):
    """'Awards 2026', 'November 2026', 'AW2026', '2026-11' → the exact issue code; other text → folded words
    that must all appear in the issue label ('november' finds every November issue)."""
    value = (value or "").strip()
    if not value:
        return None
    code = normalize_issue(value)
    if re.fullmatch(r"\d{4}-\d{2}", code):
        return code, None
    return None, fold(value).split()


def source_test(args, default):
    """Function telling whether a review source passes the 'source' and 'exclude_source' parameters."""
    wanted = (args.get("source") or "").strip()
    getlist = getattr(args, "getlist", None)
    excluded = set(getlist("exclude_source") if getlist else [args.get("exclude_source")] if args.get("exclude_source") else [])
    if not wanted and not excluded:
        return None
    return lambda name: (not wanted or (name or default) == wanted) and (name or default) not in excluded


def same_work(name, wanted):
    """Folded composition names: the same work, or a movement or excerpt of it ('…, movement: …', '…: Overture')."""
    return name == wanted or name.startswith(wanted) and name[len(wanted):].startswith((":", ", movement"))


def scan(path, root_tag, child_tag):
    # Only the root and the records are reported to Python, not every field inside them.
    context = XML.iterparse(str(path), events=("start", "end"), tag=(root_tag, child_tag), **SAFE_PARSER)
    event, root = next(context)
    if root.tag != root_tag or root.getroottree().docinfo.doctype:
        raise ValueError(f"Expected <{root_tag}> from gramophone_to_xml.py in {path.name}")
    yield root
    for event, element in context:
        if event == "end" and element.tag == child_tag and element.getparent() is root:
            yield element
            root.remove(element)


def children(node, fields, text):
    """A record's fields in one pass over its child elements: ({field: text}, the <body> element or None)."""
    row = dict.fromkeys(fields, "")
    body = None
    for child in node:
        tag = child.tag
        if tag in row:
            row[tag] = text(child.text or "")
        elif tag == "body":
            body = child
    return row, body


MB_FILE = "musicbrainz.json"        # per source, beside metadata.xml; written by mb_match.py
MB_MAX_WORKS = 80                   # works listed per release in the reader (box sets have hundreds)

class Strings(dict):
    """One shared copy of each repeated value (composer names, instruments…): less memory, faster loading."""
    def __call__(self, value):
        return self.setdefault(value, value)


class Folder(dict):
    """fold() with a memory: most field values repeat many times."""
    def __call__(self, value):
        result = self.get(value)
        if result is None:
            result = self[value] = fold(value)
        return result


@contextmanager
def paused_gc():
    """Python's cycle collector would scan the millions of new objects again and again while loading."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


def freeze_gc():
    """Keep the loaded tables out of later collections (they are freed normally when replaced)."""
    if hasattr(gc, "freeze"):
        gc.freeze()


def body_paragraphs(fragment):
    """Split a stored HTML fragment into paragraph-sized HTML strings."""
    fragment = (fragment or "").strip()
    if not fragment:
        return []
    if PARAGRAPH.search(fragment):
        # Some files mix bare text with </p><p>; let an HTML parser normalise it.
        root = LH.fragment_fromstring(fragment, create_parent="div", parser=LH.HTMLParser(no_network=True))
        parts, loose = [], [root.text or ""]
        for child in root:
            if child.tag == "p":
                if "".join(loose).strip():
                    parts.append("".join(loose).strip())
                loose = []
                inner = (child.text or "") + "".join(LH.tostring(c, encoding="unicode") for c in child)
                if inner.strip():
                    parts.append(inner.strip())
                loose.append(child.tail or "")
            else:
                loose.append(LH.tostring(child, encoding="unicode"))
        if "".join(loose).strip():
            parts.append("".join(loose).strip())
        return parts
    return [part.strip() for part in BREAKS.split(fragment) if part.strip()]


BLOCKS = {"div", "p", "ul", "ol", "blockquote", "pre", "h2", "h3", "h4", "h5", "h6", "hr"}


def add_paragraph(parent, value):
    """Add one review paragraph to an EPUB page as a <p> where possible."""
    before = len(parent)
    add_body(parent, value, "")
    for node in parent[before:]:
        if XML.QName(node).localname == "p":
            node.attrib.pop("class", None)
            node.text = (node.text or "").strip()
        elif XML.QName(node).localname == "div" and not any(
                isinstance(c.tag, str) and XML.QName(c).localname in BLOCKS for c in node):
            node.tag = XML.QName(XML.QName(node).namespace, "p").text


COVER_STATUS = "gramophone_covers_status.json"       # shared with gramophone_covers.py
COVER_SOURCES = "gramophone_covers_sources.json"


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix="." + path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=1, sort_keys=True)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def cover_key(name):
    """Match a review slug to an image file name: accents, case and Unicode form ignored."""
    return fold(unicodedata.normalize("NFC", name))


def picture_hash(data):
    """64-bit difference hash as 16 hex digits, the same as gramophone_covers.dhash.

    It lets the cover downloader recognise the rejected picture again even when another
    site serves it re-encoded or resized. Returns "" if Pillow is not installed.
    """
    try:
        import io
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as image:
            px = list(ImageOps.exif_transpose(image).convert("L").resize((9, 8), Image.LANCZOS).tobytes())
    except Exception:
        return ""
    value = 0
    for row in range(8):
        for col in range(8):
            value = (value << 1) | int(px[row * 9 + col] > px[row * 9 + col + 1])
    return f"{value:016x}"


class GramophoneArchive:
    def __init__(self, paths, revision, images=None, sources=(), name="Gramophone"):
        """paths: the main (Gramophone) files; sources: [(name, {"metadata":…, "works":…, "bodies":…})]."""
        self.paths, self.revision = paths, revision
        self.parts = [(name, paths), *[(n, p) for n, p in sources]]
        self.images = Path(images) if images else None
        self.meta_lock = RLock()       # step 1 (metadata) and the merged view
        self.works_lock = Lock()       # step 2 (work credits), may run in the background
        self.cover_lock = RLock()
        self.cache = {}                # source number → its reviews (and work credits once read)
        self.view_key = self.view = None
        self.works_thread = None
        self.covers_key = None
        self.covers = {}
        self.mb_lock = Lock()          # MusicBrainz matches (musicbrainz.json per source)
        self.mb_cache = None

    # ---------- covers ----------

    def cover_index(self):
        """{folded slug: (file name, version)} for data/gramophone/images, rebuilt when the folder changes."""
        if self.images is None:
            return {}
        try:
            info = self.images.stat()
        except OSError:
            return {}
        key = (info.st_mtime_ns, info.st_ino)
        with self.cover_lock:
            if key == self.covers_key:
                return self.covers
            index, exact = {}, {}
            with os.scandir(self.images) as entries:
                for entry in entries:
                    stem, ext = os.path.splitext(entry.name)
                    if entry.name.startswith(".") or ext.lower() not in IMAGE_TYPES or not entry.is_file():
                        continue
                    stat = entry.stat()
                    value = (entry.name, f"{stat.st_mtime_ns:x}{stat.st_size:x}")
                    folded = cover_key(stem)
                    # Prefer a file whose name matches exactly, then .jpg over other types.
                    rank = (stem != unicodedata.normalize("NFC", stem), ext.lower() not in (".jpg", ".jpeg"))
                    if folded not in index or rank < exact[folded]:
                        index[folded], exact[folded] = value, rank
            self.covers_key, self.covers = key, index
            return index

    def cover_of(self, review, index=None):
        slug = review["row"]["html_file"]
        return (index if index is not None else self.cover_index()).get(cover_key(slug)) if slug else None

    def cover_file(self, rid, thumbnail=False):
        """Return (path, mimetype) of a review's cover, or None."""
        review = self.load_reviews()["reviews"].get(rid)
        found = review and self.cover_of(review)
        if not found:
            return None
        path = self.images / found[0]
        mimetype = IMAGE_TYPES[path.suffix.lower()]
        if thumbnail:
            small = self.thumbnail(path, found[1])
            if small:
                return small, "image/jpeg"
        return path, mimetype

    def reject_cover(self, rid):
        """Remove a review's wrong cover and mark it in the cover downloader's status file.

        The image files are moved to images/.wrong_covers (hidden from the viewer and the
        downloader; delete that folder whenever you like). gramophone_covers_status.json gets
        {"status": "wrong_cover", "checked": date, "rejected": [sha1, ...]}, so the review
        counts as missing again and a downloader can refuse the very same image. A matching
        entry in gramophone_covers_sources.json is moved into the status entry.
        Returns the number of files removed, or None if the review is unknown.
        """
        review = self.load_reviews()["reviews"].get(rid)
        slug = review and review["row"]["html_file"]
        if not slug or self.images is None:
            return None
        folded = cover_key(slug)
        with self.cover_lock:
            found = []
            if self.images.is_dir():
                with os.scandir(self.images) as entries:
                    for entry in entries:
                        stem, ext = os.path.splitext(entry.name)
                        if not entry.name.startswith(".") and ext.lower() in IMAGE_TYPES and entry.is_file() \
                                and cover_key(stem) == folded:
                            found.append(Path(entry.path))
            trash = self.images / ".wrong_covers"
            hashes, pictures = [], []
            for path in found:
                info = path.stat()
                data = path.read_bytes()
                hashes.append(hashlib.sha1(data).hexdigest())
                picture = picture_hash(data)
                if picture:
                    pictures.append(picture)
                version = f"{info.st_mtime_ns:x}{info.st_size:x}"
                thumb = hashlib.sha1(f"{path.name}|{version}|{THUMB_SIZE}".encode()).hexdigest() + ".jpg"
                (self.images / ".thumbnails" / thumb).unlink(missing_ok=True)
                trash.mkdir(exist_ok=True)
                target = trash / path.name
                if target.exists():
                    target = trash / f"{path.stem}.{datetime.now():%Y%m%d-%H%M%S}{path.suffix}"
                os.replace(path, target)
            self.covers_key = None                     # rebuild the cover index on the next request

            folder = self.paths["metadata"].parent
            status_path, sources_path = folder / COVER_STATUS, folder / COVER_SOURCES
            status = read_json(status_path, {})
            old = status.get(slug) if isinstance(status.get(slug), dict) else {}
            entry = {"status": "wrong_cover", "checked": date.today().isoformat(),
                     "rejected": list(dict.fromkeys(list(old.get("rejected", [])) + hashes))}
            dhashes = list(dict.fromkeys(list(old.get("rejected_dhash", [])) + pictures))
            if dhashes:
                entry["rejected_dhash"] = dhashes
            for key in ("rejected_sources",):
                if old.get(key):
                    entry[key] = old[key]
            sources = read_json(sources_path, None)
            source = None
            if isinstance(sources, dict) and slug in sources:
                source = sources.pop(slug)
            elif isinstance(sources, list):
                keep = [s for s in sources if not (isinstance(s, dict) and s.get("slug") == slug)]
                if len(keep) != len(sources):
                    source = [s for s in sources if s not in keep]
                    sources = keep
            if source is not None:
                entry.setdefault("rejected_sources", []).append(source)
                write_json(sources_path, sources)
            status[slug] = entry
            write_json(status_path, status)
            return len(found)

    def thumbnail(self, path, version):
        """Small JPEG copy, cached in images/.thumbnails. Needs Pillow; otherwise the full image is used."""
        try:
            from PIL import Image
        except ImportError:
            return None
        folder = self.images / ".thumbnails"
        name = hashlib.sha1(f"{path.name}|{version}|{THUMB_SIZE}".encode()).hexdigest() + ".jpg"
        target = folder / name
        if target.is_file():
            return target
        try:
            folder.mkdir(exist_ok=True)
            with Image.open(path) as image:
                image.draft("RGB", (THUMB_SIZE, THUMB_SIZE))
                image = image.convert("RGB")
                image.thumbnail((THUMB_SIZE, THUMB_SIZE))
                handle, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
                with os.fdopen(handle, "wb") as stream:
                    image.save(stream, "JPEG", quality=82, optimize=True)
            os.replace(temporary, target)
            return target
        except Exception:
            return None

    # ---------- loading ----------
    # Each source is read in two steps and kept on its own, so a change to one source does not reload
    # the others: (1) metadata.xml, enough for CD Search; (2) works.xml, needed for Work Search, the
    # composer lists and the review pages. Step 2 runs in the background after step 1; load() waits for it.

    def part_key(self, number):
        """(metadata, works, bodies) revisions of one source, or None if a further source is missing."""
        try:
            return tuple(self.revision(self.parts[number][1][name].stat()) for name in ("metadata", "works", "bodies"))
        except OSError:
            if number == 0:
                raise
            return None

    def keys(self):
        return tuple(self.part_key(n) for n in range(len(self.parts)))

    def body_stream(self, review):
        return self.parts[review["part"]][1]["bodies"].open("rb")

    def load_reviews(self):
        """The archive with every review; work credits may still be loading (data["complete"] is False)."""
        with self.meta_lock:
            for number in range(len(self.parts)):
                key = self.part_key(number)
                entry = self.cache.get(number)
                if key is None:
                    self.cache.pop(number, None)
                elif entry is None or (entry["meta_key"], entry["bodies_key"]) != (key[0], key[2]):
                    self.cache[number] = self.read_reviews(number, key)
            data = self.assemble()
            if not data["complete"] and not (self.works_thread and self.works_thread.is_alive()):
                self.works_thread = Thread(target=self.load_quietly, name="record-review-works", daemon=True)
                self.works_thread.start()
            return data

    def load(self):
        """The complete archive, work credits included (waits for them if they are still loading)."""
        for _ in range(5):                     # again if a source changes while its credits are read
            self.load_reviews()
            with self.works_lock:
                with self.meta_lock:
                    todo = []
                    for number, entry in sorted(self.cache.items()):
                        key = self.part_key(number)
                        if key and (entry["works"] is None or entry["works_key"] != key[1]):
                            todo.append((number, entry))
                for number, entry in todo:
                    self.read_works(number, entry)
            data = self.load_reviews()
            if data["complete"]:
                return data
        raise ValueError("The record review archive keeps changing while being read. Please retry.")

    def load_quietly(self):
        try:
            self.load()
        except Exception as exc:               # the next request reports it
            print(f"Record reviews: loading the work credits failed: {exc}", file=sys.stderr, flush=True)

    def warm_up(self):
        """Start loading in the background (at server start), so the first visit need not wait."""
        def start():
            try:
                self.load_reviews()
            except Exception as exc:
                print(f"Record reviews: loading failed: {exc}", file=sys.stderr, flush=True)
        Thread(target=start, name="record-review-start", daemon=True).start()

    def assemble(self):
        """Merge the sources into the tables the searches use; cached until a source changes."""
        entries = [(n, self.cache.get(n)) for n in range(len(self.parts))]
        key = tuple((id(e), id(e["works"]) if e and e["works"] else None) if e else None for _, e in entries)
        if key == self.view_key:
            return self.view
        reviews, order, credits, groups, warnings, part_ok, names = {}, [], [], {}, [], [], []
        for number, entry in entries:
            name = self.parts[number][0]
            if entry is None:
                warnings.append(f"{name}: data files are missing; this source is not shown.")
                part_ok.append(False)
                continue
            names.append(name)
            part_ok.append(entry["bodies_ok"])
            warnings.extend(entry["warnings"])
            clash = reviews.keys() & entry["reviews"].keys()
            if clash:
                warnings.append(f"{name}: {len(clash)} review(s) already in another source were skipped.")
                reviews.update((rid, r) for rid, r in entry["reviews"].items() if rid not in clash)
                order.extend(rid for rid in entry["order"] if rid not in clash)
            else:
                reviews.update(entry["reviews"])
                order.extend(entry["order"])
            works = entry["works"]
            if works and clash:
                credits.extend(c for c in works["credits"] if c["row"]["review_id"] not in clash)
                groups.update((k, v) for k, v in works["groups"].items() if k[0] not in clash)
            elif works:
                credits.extend(works["credits"])
                groups.update(works["groups"])
            if works:
                warnings.extend(works["warnings"])
        if len(names) > 1:            # newest first across all sources, undated last
            order.sort(key=lambda rid: reviews[rid]["issue_key"], reverse=True)
            order.sort(key=lambda rid: not reviews[rid]["issue_key"])
        self.view_key = key
        self.view = {"reviews": reviews, "order": order, "credits": credits, "groups": groups,
                     "part_ok": part_ok, "bodies_ok": all(part_ok), "sources": names, "warnings": warnings,
                     "text_count": sum(1 for r in reviews.values() if r["span"]),
                     "complete": all(e is None or e["works"] is not None for _, e in entries)}
        return self.view

    def text_ok(self, review):
        """The review has text and its source's bodies file belongs to the same import."""
        return bool(review and review["span"]) and self.load_reviews()["part_ok"][review["part"]]

    def read_reviews(self, number, key):
        """Step 1 for one source: metadata.xml (and the bodies file's import stamp)."""
        name, paths = self.parts[number]
        prefix = "" if number == 0 else f"{name}: "
        reviews, order, warnings = {}, [], []
        text, folded_text = Strings(), Folder()
        with paused_gc():
            nodes = scan(paths["metadata"], "gramophone_metadata", "review")
            generation = next(nodes).get("generation", "")
            fields = REVIEW_FIELDS + EXTRA_FIELDS
            for node in nodes:
                rid = node.get("id")
                if not rid or rid in reviews:
                    raise ValueError(f"{prefix}Missing or duplicate review ID")
                row, body = children(node, fields, text)
                span = None
                if body is not None and body.get("status") == "available":
                    offset, length = int(body.get("offset", "-1")), int(body.get("length", "0"))
                    if offset < 0 or not 0 < length <= MAX_BODY:
                        raise ValueError(f"{prefix}Invalid body offset for {rid}")
                    span = (offset, length)
                row["id"] = rid
                row["source"] = name
                row["issue"] = text(normalize_issue(row["issue"]))
                folded = {field: folded_text(row[field]) for field in REVIEW_FIELDS}
                reviews[rid] = {"row": row, "fold": folded, "span": span, "part": number,
                                "issue_key": issue_key(row["issue"]), "issue_label": folded_text(issue_label(row["issue"])),
                                "all": FIELD_BREAK.join([*(folded[f] for f in REVIEW_FIELDS if f != "html_file"), fold(rid)]),
                                "credits": ()}
                order.append(rid)
        with paths["bodies"].open("rb") as stream:
            head = stream.read(4096).decode("utf-8", "replace")
        match = re.search(r'<gramophone_bodies\b[^>]*\bgeneration="([^"]*)"', head)
        if not match:
            raise ValueError(f"{prefix}bodies.xml is not a record review bodies file")
        if match.group(1) != generation:
            warnings.append(f"{prefix}metadata.xml and bodies.xml come from different imports; re-run the converter.")
        if self.part_key(number) != key:
            raise ValueError("The record review archive changed while being read. Please retry.")
        freeze_gc()
        return {"meta_key": key[0], "bodies_key": key[2], "generation": generation, "reviews": reviews,
                "order": order, "bodies_ok": match.group(1) == generation, "warnings": warnings,
                "works": None, "works_key": None}

    def read_works(self, number, entry):
        """Step 2 for one source: works.xml, attached to the reviews read in step 1."""
        name, paths = self.parts[number]
        prefix = "" if number == 0 else f"{name}: "
        key = self.part_key(number)
        reviews = entry["reviews"]
        credits, groups, by_review, warnings = [], {}, {}, []
        text, folded_text, joined = Strings(), Folder(), Strings()
        with paused_gc():
            nodes = scan(paths["works"], "gramophone_work_credits", "credit")
            generation = next(nodes).get("generation", "")
            for node in nodes:
                rid = node.get("review_id", "")
                if number and rid not in reviews:
                    continue
                row, _ = children(node, CREDIT_FIELDS, text)
                row["review_id"] = rid
                folded = {field: folded_text(row[field]) for field in CREDIT_FIELDS}
                credit = {"row": row, "fold": folded, "index": (number, len(credits)),
                          "all": joined(FIELD_BREAK.join([folded[f] for f in CREDIT_FIELDS if f != "html_file"]))}
                credits.append(credit)
                by_review.setdefault(rid, []).append(credit)
                groups.setdefault((rid, row["composer"], row["composition"]), []).append(credit)
        if generation != entry["generation"]:
            warnings.append(f"{prefix}works.xml comes from a different import than metadata.xml.")
        if self.part_key(number) != key:
            raise ValueError("The record review archive changed while being read. Please retry.")
        for rid, review in reviews.items():
            review["credits"] = by_review.get(rid, ())
        freeze_gc()
        with self.meta_lock:
            entry["works"] = {"credits": credits, "groups": groups, "warnings": warnings}
            entry["works_key"] = key[1]

    def read_body(self, stream, rid, review):
        offset, length = review["span"]
        stream.seek(offset)
        raw = stream.read(length)
        node = XML.fromstring(raw, XML.XMLParser(**SAFE_PARSER))
        if len(raw) != length or node.tag != "body" or node.get("review_id") != rid or node.getroottree().docinfo.doctype:
            raise ValueError("The review text does not match its metadata record.")
        return body_paragraphs(node.findtext("html", ""))

    # ---------- public views ----------

    def summary(self, review, index=None):
        row = review["row"]
        works = list(dict.fromkeys((c["row"]["composer"], c["row"]["composition"]) for c in review["credits"]))
        cover = self.cover_of(review, index)
        return dict(row, issueLabel=issue_label(row["issue"]), hasText=bool(review["span"]),
                    workCount=len(works), composers=list(dict.fromkeys(w[0] for w in works if w[0]))[:6],
                    cover=cover[1] if cover else None)

    def works_of(self, review):
        groups = {}
        for credit in review["credits"]:
            row = credit["row"]
            groups.setdefault((row["composer"], row["composition"]), []).append(
                {k: row[k] for k in ("artist", "instrument", "singing_role")})
        return [{"composer": k[0], "composition": k[1], "credits": v} for k, v in groups.items()]

    def search_cds(self, args):
        data = self.load_reviews()
        query = Query(args.get("q", ""))
        filters = [(f, fold(args.get(f, ""))) for f in CD_FILTERS if fold(args.get(f, ""))]
        years = year_range(args.get("year"))
        issue = issue_filter(args.get("issue"))
        text = args.get("text", "")
        source = source_test(args, self.parts[0][0])
        hits = []
        for rid in data["order"]:
            r = data["reviews"][rid]
            if source and not source(r["row"]["source"]):
                continue
            if query and not query.matches(r["all"]):
                continue
            if any(value not in r["fold"][field] for field, value in filters):
                continue
            if years and not (r["issue_key"][:4].isdigit() and years[0] <= int(r["issue_key"][:4]) <= years[1]):
                continue
            if issue and (r["row"]["issue"] != issue[0] if issue[0] else
                          not all(t in r["issue_label"] for t in issue[1])):
                continue
            if (text == "yes" and not r["span"]) or (text == "no" and r["span"]):
                continue
            hits.append(r)
        sort, direction = (args.get("sort") or "issue:desc").partition(":")[::2]
        sort = sort if sort in CD_SORTS else "issue"
        hits.sort(key=lambda r: r["issue_key"] if sort == "issue" else (r["fold"][sort] == "", r["fold"][sort]),
                  reverse=direction == "desc")
        if sort == "issue" and direction == "desc":
            hits.sort(key=lambda r: not r["row"]["issue"])  # undated last, stable
        return hits

    def search_works(self, args):
        data = self.load()
        query = Query(args.get("q", ""))
        filters = [(f, fold(args.get(f, ""))) for f in WORK_FILTERS if fold(args.get(f, ""))]
        # From a review's work list: this very work (and its movements), not every title containing the words.
        exact = fold(args.get("composition", "")) if args.get("composition_exact") == "1" else ""
        if exact:
            filters = [(f, v) for f, v in filters if f != "composition"]
        text = args.get("text", "")
        source = source_test(args, self.parts[0][0])
        matched = {}
        for credit in data["credits"]:
            # All conditions must hold for the same work/artist row.
            if query and not query.matches(credit["all"]):
                continue
            if any(value not in credit["fold"][field] for field, value in filters):
                continue
            if exact and not same_work(credit["fold"]["composition"], exact):
                continue
            row = credit["row"]
            review = data["reviews"].get(row["review_id"])
            if source and not source(review["row"]["source"] if review else ""):
                continue
            if text == "yes" and not (review and review["span"]) or text == "no" and review and review["span"]:
                continue
            matched.setdefault((row["review_id"], row["composer"], row["composition"]), set()).add(credit["index"])
        sort, direction = (args.get("sort") or "composer:asc").partition(":")[::2]
        sort = sort if sort in WORK_SORTS else "composer"
        keys = list(matched)

        def sort_key(key):
            rid, composer, composition = key
            review = data["reviews"].get(rid)
            issue = review["issue_key"] if review else ""
            first = data["groups"][key][0]["fold"]
            value = {"composer": first["composer"], "composition": first["composition"],
                     "cd_title": first["cd_title"], "issue": issue}[sort]
            return (value == "", value, first["composer"], first["composition"], issue)
        keys.sort(key=sort_key, reverse=direction == "desc")
        return [(key, matched[key]) for key in keys]

    def work_group(self, key, hits):
        data = self.load()
        rid, composer, composition = key
        review = data["reviews"].get(rid)
        credits = data["groups"][key]
        cd = review["row"] if review else {}
        return {"reviewId": rid, "composer": composer, "composition": composition,
                "cdTitle": cd.get("title") or credits[0]["row"]["cd_title"],
                "label": cd.get("label", ""), "author": cd.get("author", ""),
                "issue": cd.get("issue", ""), "issueLabel": issue_label(cd.get("issue", "")),
                "source": cd.get("source", self.parts[0][0]), "rating": cd.get("rating", ""), "date": cd.get("date", ""),
                "hasText": bool(review and review["span"]), "known": review is not None,
                "credits": [dict({k: c["row"][k] for k in ("artist", "instrument", "singing_role")},
                                 match=c["index"] in hits) for c in credits]}

    def recording_index(self, data):
        """recording_key -> [review ids] over all sources (built once per loaded archive)."""
        cached = getattr(self, "_recording_cache", None)
        if cached and cached[0] is data:
            return cached[1]
        from recording_key import recording_key
        index = {}
        for rid, review in data["reviews"].items():
            row = review["row"]
            key = recording_key(row["label"], row["catalogue_number"])
            if key:
                review["recording_key"] = key
                index.setdefault(key, []).append(rid)
        self._recording_cache = (data, index)
        return index

    def musicbrainz(self, data):
        """({review id: MusicBrainz match}, {release group id: [review ids]}) from each source's
        musicbrainz.json (written by mb_match.py beside metadata.xml); re-read when a file changes."""
        files = [paths["metadata"].parent / MB_FILE for _, paths in self.parts]
        stamps = []
        for path in files:
            try:
                info = path.stat()
                stamps.append((info.st_mtime_ns, info.st_size))
            except OSError:
                stamps.append(None)
        key = (id(data), tuple(stamps))
        with self.mb_lock:
            if self.mb_cache and self.mb_cache[0] == key:
                return self.mb_cache[1]
            by_review, by_group = {}, {}
            for number, path in enumerate(files):
                if stamps[number] is None:
                    continue
                try:
                    with path.open(encoding="utf-8") as stream:
                        matches = json.load(stream)["matches"]
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    print(f"Record reviews: {path} could not be read: {exc}", file=sys.stderr, flush=True)
                    continue
                for rid, m in matches.items():
                    review = data["reviews"].get(rid)
                    if review is None or review["part"] != number or not m.get("release"):
                        continue
                    works = [(w.get("title") or "", ", ".join(w.get("composers") or ()))
                             for w in (m.get("works") or ())[:MB_MAX_WORKS]]
                    by_review[rid] = {
                        "release": m["release"], "releaseGroup": m.get("release_group") or "",
                        "title": m.get("title") or "", "date": m.get("date") or "",
                        "labels": [x for x in dict.fromkeys(m.get("labels") or ()) if x],
                        "catnos": [x for x in dict.fromkeys(m.get("catnos") or ()) if x],
                        "barcode": m.get("barcode") or "", "formats": m.get("formats") or [],
                        "confidence": m.get("confidence") or "", "works": works,
                        "workCount": len(m.get("works") or ())}
                    if m.get("release_group"):
                        by_group.setdefault(m["release_group"], []).append(rid)
                del matches
            self.mb_cache = (key, (by_review, by_group))
            return self.mb_cache[1]

    def related_reviews(self, data, rid, review):
        """Other reviews (any source) of the same recording: same catalogue number (for short all-digit
        numbers also a shared label word), or the same MusicBrainz release group (reissues, other formats)."""
        index = self.recording_index(data)
        key = review.get("recording_key")
        found = {}
        if key:
            label_words = set(review["fold"]["label"].split())
            for other in index.get(key, ()):
                theirs = data["reviews"][other]
                if key.isdigit() and len(key) < 6 and not label_words & set(theirs["fold"]["label"].split()):
                    continue
                found[other] = "catalogue"
        mb_reviews, mb_groups = self.musicbrainz(data)
        mine = mb_reviews.get(rid)
        if mine and mine["releaseGroup"]:
            for other in mb_groups.get(mine["releaseGroup"], ()):
                found.setdefault(other, "musicbrainz")
        found.pop(rid, None)
        out = []
        for other, via in found.items():
            theirs = data["reviews"][other]
            row = theirs["row"]
            out.append({"id": other, "title": row["title"], "source": row["source"], "author": row["author"],
                        "issueLabel": issue_label(row["issue"]), "rating": row.get("rating", ""),
                        "hasText": bool(theirs["span"]), "via": via,
                        "catno": row["catalogue_number"] if via == "musicbrainz" else "",
                        "_sort": theirs["issue_key"] or ""})
        out.sort(key=lambda r: r.pop("_sort"), reverse=True)
        return out

    def review(self, rid):
        data = self.load()
        review = data["reviews"].get(rid)
        if review is None:
            return None
        result = {"review": self.summary(review), "works": self.works_of(review), "paragraphs": None,
                  "related": self.related_reviews(data, rid, review),
                  "musicbrainz": self.musicbrainz(data)[0].get(rid)}
        if self.text_ok(review):
            with self.body_stream(review) as stream:
                result["paragraphs"] = self.read_body(stream, rid, review)
        return result

    def facets(self):
        data = self.load()
        def distinct(values):
            return sorted({v for v in values if v}, key=fold)
        reviews, credits = data["reviews"].values(), data["credits"]
        issues = sorted({r["row"]["issue"] for r in reviews if r["row"]["issue"]}, key=issue_key, reverse=True)
        return {"source": list(data["sources"]),
                "issue": [issue_label(code) for code in issues],   # newest first, Awards between November and October
                "label": distinct(r["row"]["label"] for r in reviews),
                "author": distinct(r["row"]["author"] for r in reviews),
                "composer": distinct(c["row"]["composer"] for c in credits),
                "instrument": distinct(c["row"]["instrument"] for c in credits)}

    def compositions(self, composer):
        """Compositions credited to exactly this composer (case/accent-insensitive)."""
        wanted = fold(composer)
        if not wanted:
            return []
        data = self.load()
        return sorted({c["row"]["composition"] for c in data["credits"]
                       if c["row"]["composition"] and c["fold"]["composer"] == wanted}, key=fold)

    def epub(self, title, ids, order, stream_factory=None):
        """Build an EPUB 3 with one chapter per selected review."""
        from datetime import datetime, timezone
        from tempfile import SpooledTemporaryFile
        from uuid import uuid4
        from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile
        data = self.load()
        chosen = [data["reviews"][rid] for rid in dict.fromkeys(ids)]
        sort, direction = (order or "issue:asc").partition(":")[::2]
        sort = sort if sort in CD_SORTS else "issue"
        chosen.sort(key=lambda r: (r["issue_key"] or "9999") if sort == "issue" else r["fold"][sort],
                    reverse=direction == "desc")
        book_stream = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
        try:
            with ExitStack() as streams, ZipFile(book_stream, "w", compression=ZIP_DEFLATED, compresslevel=6) as book:
                opened = {}

                def bodies_of(review):         # one open bodies file per source
                    part = review["part"]
                    if part not in opened:
                        factory = stream_factory if part == 0 and stream_factory else lambda: self.body_stream(review)
                        opened[part] = streams.enter_context(factory())
                    return opened[part]
                book.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
                book.writestr("META-INF/container.xml", CONTAINER)
                book.writestr("EPUB/style.css", STYLE)
                package = XML.Element(f"{{{OPF}}}package", nsmap={None: OPF, "dc": DC},
                                      attrib={"version": "3.0", "unique-identifier": "book-id", LANG: "en"})
                metadata = sub(package, "metadata")
                for key, value in (("identifier", "urn:uuid:" + str(uuid4())), ("title", title), ("language", "en")):
                    node = XML.SubElement(metadata, f"{{{DC}}}{key}")
                    node.text = value
                    if key == "identifier":
                        node.set("id", "book-id")
                sub(metadata, "meta", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), property="dcterms:modified")
                manifest = sub(package, "manifest")
                sub(manifest, "item", id="nav", href="nav.xhtml", properties="nav", **{"media-type": "application/xhtml+xml"})
                sub(manifest, "item", id="css", href="style.css", **{"media-type": "text/css"})
                spine = sub(package, "spine")
                sub(spine, "itemref", idref="nav")
                nav, nav_body = xhtml_page(title)
                sub(nav_body, "h1", title)
                toc = sub(nav_body, "nav", **{f"{{{EPUB}}}type": "toc"})
                sub(toc, "h2", "Contents")
                listing = sub(toc, "ol")
                for i, review in enumerate(chosen, 1):
                    row = review["row"]
                    cd = row["title"].strip() or "(Untitled)"
                    chapter = f"{cd} - {row['author'].strip()}" if row["author"].strip() else cd
                    identifier, file = f"review-{i}", f"review-{i}.xhtml"
                    sub(sub(listing, "li"), "a", chapter, href=file)
                    sub(manifest, "item", id=identifier, href=file, **{"media-type": "application/xhtml+xml"})
                    sub(spine, "itemref", idref=identifier)
                    page, body = xhtml_page(chapter)
                    header = sub(body, "header", **{"class": "metadata"})
                    sub(header, "h1", cd)
                    if row["artists"].strip():
                        sub(header, "p", row["artists"].strip(), **{"class": "artists"})
                    when = issue_label(row["issue"]) or row.get("date", "")
                    facts = [v for v in (row["label"], row["catalogue_number"], when) if v.strip()]
                    if len(self.parts) > 1:
                        stars = row.get("rating", "")
                        facts.append(row["source"] + (f" ({'★' * int(stars)})" if stars.isdigit() and 0 < int(stars) <= 5 else ""))
                    if facts:
                        sub(header, "p", " · ".join(facts), **{"class": "facts"})
                    if row["author"].strip():
                        sub(header, "p", "Reviewed by " + row["author"].strip(), **{"class": "facts"})
                    works = self.works_of(review)
                    if works:
                        listing_works = sub(header, "ul", **{"class": "works"})
                        for work in works:
                            item = sub(listing_works, "li")
                            name = " – ".join(v for v in (work["composer"], work["composition"]) if v)
                            sub(item, "strong", name or "Work")
                            people = []
                            for credit in work["credits"]:
                                extra = ", ".join(v for v in (credit["instrument"], credit["singing_role"]) if v)
                                people.append(credit["artist"] + (f" ({extra})" if extra else ""))
                            if any(people):
                                item[-1].tail = ": " + "; ".join(p for p in people if p)
                    for paragraph in self.read_body(bodies_of(review), row["id"], review):
                        add_paragraph(body, paragraph)
                    book.writestr("EPUB/" + file, xml_bytes(page))
                book.writestr("EPUB/nav.xhtml", xml_bytes(nav))
                book.writestr("EPUB/package.opf", xml_bytes(package))
            book_stream.seek(0)
            return book_stream
        except BaseException:
            book_stream.close()
            raise
