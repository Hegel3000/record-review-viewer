#!/usr/bin/env python3
"""Serve the record review viewer on this computer (all features, including covers and EPUB export).

    python3 viewer/server.py --config path/to/config.json [--port 8000]

There is no password here: keep it on localhost or a network you trust.
"""
import argparse
import ipaddress
from pathlib import Path
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, request, send_file, url_for

from config import load_archive
from nyrb_epub import epub_filename

UI = Path(__file__).resolve().parent / "ui"
ASSETS = {"library.css", "gramophone.js", "fonts.css", "palettes.css", "dialogs.js", "fonts-pref.js",
          "source-toggles.js"}
CID = "records"


def page_of(items, args):
    size = min(100, max(10, args.get("limit", 25, type=int)))
    page = min(max(1, args.get("page", 1, type=int)), max(1, (len(items) + size - 1) // size))
    return items[(page - 1) * size:page * size], page, size


def create_app(config_path):
    archive, title = load_archive(config_path)
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
    app.extensions["archive"] = archive
    epub_slot, pending, pending_lock = BoundedSemaphore(1), {}, Lock()

    @app.before_request
    def check_host():
        # Allow localhost and direct private addresses, not arbitrary DNS names.
        try:
            host = urlsplit("//" + request.host).hostname
            if host == "localhost":
                return
            ip = ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_private or ip.is_link_local:
                return
        except ValueError:
            pass
        abort(403)

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def state(data):
        return dict(totalRecords=len(data["order"]), textCount=data["text_count"],
                    creditCount=len(data["credits"]) if data["complete"] else None,
                    worksLoading=not data["complete"], warnings=data["warnings"], title=title,
                    sources=data["sources"])

    def same_origin(purpose):
        if request.headers.get("Origin") != request.host_url.rstrip("/") \
                or request.headers.get("X-Content-Viewer") != purpose:
            abort(403)

    @app.get("/")
    @app.get(f"/collections/{CID}")
    def index():
        if request.path == "/":
            return app.redirect(f"/collections/{CID}")
        return send_file(UI / "gramophone.html")

    @app.get("/favicon.svg")
    def favicon():
        return send_file(UI / "favicon.svg", mimetype="image/svg+xml")

    @app.get("/apple-touch-icon.png")
    def touch_icon():
        return send_file(UI / "apple-touch-icon.png", mimetype="image/png")

    @app.get("/assets/<name>")
    def assets(name):
        if name not in ASSETS:
            abort(404)
        return send_file(UI / name)

    @app.get(f"/api/{CID}/cds")
    def cds():
        hits = archive.search_cds(request.args)
        if request.args.get("selection") == "text":
            return jsonify(ids=[r["row"]["id"] for r in hits if r["span"]])
        rows, page, size = page_of(hits, request.args)
        covers = archive.cover_index()
        return jsonify(rows=[archive.summary(r, covers) for r in rows], total=len(hits), page=page, limit=size,
                       textMatches=sum(1 for r in hits if r["span"]), **state(archive.load_reviews()))

    @app.get(f"/api/{CID}/works")
    def works():
        groups = archive.search_works(request.args)
        reviews = archive.load()["reviews"]
        with_text = list(dict.fromkeys(k[0] for k, _ in groups if k[0] in reviews and reviews[k[0]]["span"]))
        if request.args.get("selection") == "text":
            return jsonify(ids=with_text)
        rows, page, size = page_of(groups, request.args)
        return jsonify(rows=[archive.work_group(k, hits) for k, hits in rows], total=len(groups), page=page,
                       limit=size, reviewMatches=len({k[0] for k, _ in groups}), textMatches=len(with_text),
                       **state(archive.load()))

    @app.get(f"/api/{CID}/review")
    def review():
        result = archive.review(request.args.get("id", ""))
        if result is None:
            abort(404)
        return jsonify(result)

    @app.get(f"/api/{CID}/facets")
    def facets():
        return jsonify(archive.facets())

    @app.get(f"/api/{CID}/compositions")
    def compositions():
        return jsonify(archive.compositions(request.args.get("composer", "")))

    @app.get(f"/api/{CID}/cover/<rid>")
    def cover(rid):
        found = archive.cover_file(rid, thumbnail=request.args.get("size") == "thumb")
        if not found:
            abort(404)
        return send_file(found[0], mimetype=found[1], conditional=True)

    @app.post(f"/api/{CID}/cover/<rid>/wrong")
    def wrong_cover(rid):
        same_origin("cover-wrong")
        removed = archive.reject_cover(rid)
        if removed is None:
            abort(404)
        return jsonify(removed=removed)

    @app.post(f"/api/{CID}/gramophone-epub")
    def build_epub():
        same_origin("gramophone-epub")
        data = request.get_json(silent=True)
        ids = data.get("ids") if isinstance(data, dict) else None
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) for i in ids) or len(ids) > 20000:
            return jsonify(error="Select at least one review with text."), 400
        try:
            filename, book_title = epub_filename(data.get("filename"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not epub_slot.acquire(blocking=False):
            return jsonify(error="Another EPUB is being built. Try again when it has finished."), 429
        try:
            reviews = archive.load()["reviews"]
            if any(not archive.text_ok(reviews.get(i)) for i in ids):
                return jsonify(error="Some selected reviews no longer have text. Clear the selection."), 409
            book = archive.epub(book_title, ids, data.get("sort"))
            token = token_urlsafe(24)
            with pending_lock:
                while len(pending) >= 4:
                    pending.pop(next(iter(pending)))[0].close()
                pending[token] = (book, filename)
            return jsonify(url=url_for("download", token=token, filename=filename))
        finally:
            epub_slot.release()

    @app.get("/epub/<token>/<filename>")
    def download(token, filename):
        with pending_lock:
            item = pending.get(token)
            if not item or item[1] != filename:
                abort(404)
            pending.pop(token)
        return send_file(item[0], mimetype="application/epub+zip", as_attachment=True, download_name=filename)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, help="JSON file naming the archive (see config.example.json)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    app = create_app(args.config)
    app.extensions["archive"].warm_up()
    app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
