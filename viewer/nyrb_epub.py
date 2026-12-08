"""Build an offline EPUB 3 from local NYRB archive records."""

from datetime import datetime, timezone
from tempfile import SpooledTemporaryFile
from urllib.parse import urljoin, urlsplit
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile
import re

from lxml import etree as XML, html

XHTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
LANG = "{http://www.w3.org/XML/1998/namespace}lang"
MARKUP = re.compile(r"</?[a-z][a-z0-9:-]*(?=[\s/>])", re.I)
TAGS = set("a b blockquote br cite code del div em h2 h3 h4 h5 h6 hr i li ol p pre q s small span strong sub sup u ul".split())
DISCARD = set("audio embed iframe math noembed noscript object plaintext script style svg template video xmp".split())
CONTAINER = b'''<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''
STYLE = """body{font-family:serif;line-height:1.55}
p{margin:.7em 0} h1{line-height:1.2} .byline{font-weight:bold}
.metadata{margin-bottom:1.4em;border-bottom:1px solid;padding-bottom:.7em}
.plain,pre{white-space:pre-wrap} .source{font-size:.9em} a{overflow-wrap:anywhere}
.words,.publication{font-size:.9em;margin:.2em 0} .skip{font-size:.9em;text-align:right;margin:0 0 1em}
ol.contents{padding-left:1.6em} ol.contents li{margin:0 0 1.1em;page-break-inside:avoid}
.contents .entry-title{font-weight:bold;margin:0} .contents p{margin:.15em 0}
.contents .reviewed,.contents .details{font-size:.9em} .notices{margin-top:2em;font-size:.85em}"""


# Short source labels for chapter titles; other sources keep their full name.
SOURCE_LABELS = {"NY Review of Books": "NYRB", "London Review of Books": "LRB",
                 "Times Literary Supplement": "TLS"}


MONTHS = "January February March April May June July August September October November December".split()


def issue_label(issue, date):
    """Readable issue/date line, e.g. "Vol. 48 No. 3 · 6 February 2026" or "February 1, 1963"."""
    issue = re.sub(r"^\s*Table of Contents\s*-\s*", "", issue or "")
    issue = re.sub(r"\s*\|[^|]*$", "", issue).strip()
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", (date or "").strip())
    if match and 1 <= int(match[2]) <= 12:
        year, month, day = match[1], MONTHS[int(match[2]) - 1], int(match[3])
        if year not in issue:
            pretty = f"{day} {month} {year}"
            issue = f"{issue} · {pretty}" if issue else pretty
    elif not issue:
        issue = (date or "").strip()
    return issue


def epub_filename(value):
    if not isinstance(value, str):
        raise ValueError("Enter an EPUB filename.")
    stem = re.sub(r"\.epub$", "", value.strip(), flags=re.I).rstrip(" .")
    if not stem or len(stem) > 100 or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]', stem):
        raise ValueError("Enter a filename of 1 to 100 characters, without slashes or other reserved characters.")
    if re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", stem, re.I):
        raise ValueError("Choose a different filename; that name is reserved.")
    return stem + ".epub", stem


def safe_link(value, base=""):
    try:
        url = urljoin(base, value.strip())
        part = urlsplit(url)
        if part.scheme in {"http", "https"} and part.hostname and not (part.username or part.password):
            return url
    except ValueError:
        pass
    return None


def sub(parent, tag, text=None, **attrs):
    namespace = XML.QName(parent).namespace
    element = XML.SubElement(parent, f"{{{namespace}}}{tag}" if namespace else tag, **attrs)
    element.text = text
    return element


def append_text(parent, value):
    if value:
        if len(parent):
            child = parent[-1]
            child.tail = (child.tail or "") + value
        else:
            parent.text = (parent.text or "") + value


def add_body(parent, value, base):
    if not MARKUP.search(value):
        sub(parent, "p", value, **{"class": "plain"})
        return
    try:
        fragment = html.fragment_fromstring(value, create_parent="div",
                                            parser=html.HTMLParser(no_network=True))
    except (XML.ParserError, XML.XMLSyntaxError):
        sub(parent, "p", value, **{"class": "plain"})
        return

    def copy(node, target):
        append_text(target, node.text)
        for child in node:
            tag = child.tag
            if isinstance(tag, str) and tag not in DISCARD:
                href = safe_link(child.get("href", ""), base) if tag == "a" and child.get("href") else None
                if tag in TAGS and (tag != "a" or href):
                    dest = sub(target, tag, **({"href": href} if href else {}))
                else:
                    dest = target
                copy(child, dest)
            append_text(target, child.tail)

    copy(fragment, sub(parent, "div"))


BLOCKS = set("blockquote br div h1 h2 h3 h4 h5 h6 hr li ol p pre ul".split())


def word_count(node):
    """Number of whitespace-separated words in an element's text; block elements separate words."""
    parts = []
    for event, element in XML.iterwalk(node, events=("start", "end")):
        block = XML.QName(element).localname in BLOCKS
        if event == "start":
            parts.append((" " if block else "") + (element.text or ""))
        else:
            parts.append((" " if block else "") + (element.tail or "" if element is not node else ""))
    return len("".join(parts).split())


def xhtml_page(title):
    root = XML.Element(f"{{{XHTML}}}html", nsmap={None: XHTML, "epub": EPUB},
                       attrib={"lang": "en", LANG: "en"})
    head = sub(root, "head")
    sub(head, "title", title)
    sub(head, "link", rel="stylesheet", type="text/css", href="style.css")
    return root, sub(root, "body")


def xml_bytes(node):
    return XML.tostring(node, encoding="UTF-8", xml_declaration=True)


def build_epub(title, rows, read_paragraphs, notices):
    """Return a seekable EPUB stream; article bodies are read one by one."""
    rows = list(rows)
    stream = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        with ZipFile(stream, "w", compression=ZIP_DEFLATED, compresslevel=6) as book:
            book.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
            book.writestr("META-INF/container.xml", CONTAINER)
            book.writestr("EPUB/style.css", STYLE)
            package = XML.Element(f"{{{OPF}}}package", nsmap={None: OPF, "dc": DC},
                                  attrib={"version": "3.0", "unique-identifier": "book-id", LANG: "en"})
            metadata = sub(package, "metadata")
            for key, value in [("identifier", "urn:uuid:" + str(uuid4())), ("title", title),
                               ("language", "en")]:
                node = XML.SubElement(metadata, f"{{{DC}}}{key}")
                node.text = value
                if key == "identifier":
                    node.set("id", "book-id")
            for notice in notices:
                XML.SubElement(metadata, f"{{{DC}}}rights").text = notice
            sub(metadata, "meta", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                property="dcterms:modified")
            manifest = sub(package, "manifest")
            sub(manifest, "item", id="nav", href="nav.xhtml", properties="nav", **{"media-type": "application/xhtml+xml"})
            sub(manifest, "item", id="css", href="style.css", **{"media-type": "text/css"})
            sub(manifest, "item", id="contents", href="contents.xhtml", **{"media-type": "application/xhtml+xml"})
            spine = sub(package, "spine")
            sub(spine, "itemref", idref="contents")
            nav, nav_body = xhtml_page(title)
            sub(nav_body, "h1", title)
            toc = sub(nav_body, "nav", **{f"{{{EPUB}}}type": "toc"})
            sub(toc, "h2", "Contents")
            listing = sub(toc, "ol")
            sub(sub(listing, "li"), "a", "Contents", href="contents.xhtml")
            landmarks = sub(nav_body, "nav", hidden="hidden", **{f"{{{EPUB}}}type": "landmarks"})
            marks = sub(landmarks, "ol")
            sub(sub(marks, "li"), "a", "Contents", href="contents.xhtml", **{f"{{{EPUB}}}type": "toc"})
            if rows:
                sub(sub(marks, "li"), "a", "Start", href="article-1.xhtml", **{f"{{{EPUB}}}type": "bodymatter"})
            contents, contents_body = xhtml_page(title + " \u2013 Contents")
            contents_body.set("class", "contents")
            sub(contents_body, "h1", title)
            sub(contents_body, "h2", "Contents")
            entries = sub(contents_body, "ol", **{"class": "contents"})
            for i, row in enumerate(rows, 1):
                author = row["author"].strip() or "Unknown author"
                article = row["title"].strip() or "(Untitled)"
                source = (row.get("source") or "").strip()
                label = SOURCE_LABELS.get(source, source)
                chapter = f"{author} - {article}" + (f" ({label})" if label else "")
                identifier = f"article-{i}"
                file = identifier + ".xhtml"
                sub(sub(listing, "li"), "a", chapter, href=file)
                sub(manifest, "item", id=identifier, href=file, **{"media-type": "application/xhtml+xml"})
                sub(spine, "itemref", idref=identifier)
                page, body = xhtml_page(chapter)
                header = sub(body, "header", **{"class": "metadata"})
                sub(header, "p", author, **{"class": "byline"})
                sub(header, "h1", article)
                reviewed = sub(header, "p")
                label = sub(reviewed, "strong", "Items reviewed:")
                label.tail = " " + (row["items_reviewed"].strip() or "Not listed")
                reviewed.set("class", "plain")
                if source:
                    sub(header, "p", source, **{"class": "publication"})
                words = sub(header, "p", **{"class": "words"})
                if i < len(rows):
                    sub(sub(body, "p", **{"class": "skip"}), "a", "Skip to next article \u2192",
                        href=f"article-{i + 1}.xhtml")
                text = sub(body, "div", **{"class": "text"})
                for paragraph in read_paragraphs(row["url"]):
                    add_body(text, paragraph, row["url"])
                count = word_count(text)
                words.text = f"{count:,} word" + ("" if count == 1 else "s")
                entry = sub(entries, "li")
                sub(sub(entry, "p", **{"class": "entry-title"}), "a", article, href=file)
                sub(entry, "p", author, **{"class": "byline"})
                reviewed = sub(entry, "p", **{"class": "reviewed plain"})
                sub(reviewed, "em", "Reviewed:").tail = " " + (row["items_reviewed"].strip() or "Not listed")
                details = [issue_label(row.get("issue", ""), row.get("date", "")), source, words.text]
                sub(entry, "p", " \u00b7 ".join(d for d in details if d), **{"class": "details"})
                if href := safe_link(row["url"]):
                    sub(sub(body, "p", **{"class": "source"}), "a", "Original article", href=href)
                book.writestr("EPUB/" + file, xml_bytes(page))
            if notices:
                for parent in (nav_body, contents_body):
                    section = sub(parent, "section", **{"class": "notices"})
                    sub(section, "h2", "Source notices")
                    for notice in notices:
                        sub(section, "p", notice)
            book.writestr("EPUB/contents.xhtml", xml_bytes(contents))
            book.writestr("EPUB/nav.xhtml", xml_bytes(nav))
            book.writestr("EPUB/package.opf", xml_bytes(package))
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise
