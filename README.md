# Record review viewer

A viewer for a searchable archive of classical record reviews: search by disc (**CD Search**) or by the
works and performers on the discs (**Work Search**), across one or more magazines.

This repository holds the **tool only**. No reviews, cover pictures or PDFs are included.

## What is here

- `viewer/` – the viewer for your own computer: `server.py` (with cover pictures and EPUB export), the archive
  reader and the page in `viewer/ui/`.
- `website/` – what turns the page into a website without a server: the password window and
  `static-site.js`, which answers the page's requests inside the browser.
- `build/` – `build_site.py` makes the encrypted website, `publish_site.sh` publishes it with GitHub Pages.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Copy `viewer/config.example.json` and point it at your archive. Each source is three XML files
(`metadata.xml`, `works.xml`, `bodies.xml`; the format is described in `viewer/gramophone_archive.py`).

## Run on your computer

```bash
.venv/bin/python viewer/server.py --config path/to/config.json
```

then open http://localhost:8000/ . There is no password here, so keep it on your own machine or network.

## Publish as a website

```bash
build/publish_site.sh path/to/config.json
```

This asks for a password (at least 12 characters), builds into `~/record-review-site`, pushes that folder to
the public repository `record-review-site` of your GitHub account and switches on Pages. Every publish
replaces that repository's history.

### How the password works

GitHub Pages cannot check a password. Instead everything is compressed and encrypted with AES-256-GCM before
it is uploaded, with a key derived from the password (PBKDF2-SHA256, 600,000 rounds). The browser decrypts it
after you type the password; a reload asks again. Anyone can download the encrypted files and try passwords
offline, so use a long one that you use nowhere else, and share it only with people who may read the archive.

### Differences from the local viewer

- Texts only: no cover pictures, no PDFs.
- No EPUB export and no selecting of reviews.
- Opening it downloads the search tables (about 22 MB for 114,000 reviews) and needs several hundred MB of
  memory, which older phones may not have. Review texts are fetched as you open them.

## Keeping things in step

The search rules in `website/static-site.js` follow `viewer/search_query.py` and
`viewer/gramophone_archive.py`; change them together.
