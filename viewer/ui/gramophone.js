"use strict";
const by = id => document.getElementById(id);
const collectionId = location.pathname.split("/").pop();
const api = path => `/api/${encodeURIComponent(collectionId)}/${path}`;
const format = new Intl.NumberFormat("en");
const storeKey = `gramophone-selection:${collectionId}`;
const selection = new Set(JSON.parse(sessionStorage.getItem(storeKey) || "[]"));
let epubBusy = false, bodyRequest, current = null, facetsLoaded = false;

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
const plural = (n, one, many = one + "s") => `${format.format(n)} ${n === 1 ? one : many}`;

// ---------- Selection, shared by both modes ----------
function saveSelection() {
  sessionStorage.setItem(storeKey, JSON.stringify([...selection]));
  by("selection-status").textContent = `${plural(selection.size, "review")} selected`;
  by("clear-selection").disabled = !selection.size;
  by("open-epub").disabled = !selection.size;
  for (const box of document.querySelectorAll(".select-review")) box.checked = selection.has(box.value);
  if (current) by("reader-select").checked = selection.has(current.id);
}
function selectBox(id, hasText, title) {
  const label = node("label", "", "result-select");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.className = "select-review";
  box.value = id;
  box.disabled = !hasText;
  box.checked = selection.has(id);
  box.setAttribute("aria-label", hasText ? `Select for EPUB: ${title}` : `No review text: ${title}`);
  box.addEventListener("change", () => {
    box.checked ? selection.add(id) : selection.delete(id);
    saveSelection();
  });
  label.append(box, document.createTextNode(hasText ? "Select" : "No text"));
  return label;
}
by("clear-selection").addEventListener("click", () => {selection.clear(); saveSelection();});

// ---------- Source buttons ----------
const sourceToggles = makeSourceToggles(by("source-toggles"), `sources-off:${collectionId}`, () => {
  cd.page = 1;
  cd.load();
  if (work.applied) {work.page = 1; work.load();}
});

// ---------- Search panels ----------
function makePanel(kind, endpoint, render, emptyAllowed) {
  const form = by(`${kind}-form`), results = by(`${kind}-results`);
  const state = {page: 1, controller: null, applied: null, loaded: false};
  async function load(jump = false) {
    state.controller?.abort();
    const active = state.controller = new AbortController();
    const params = new URLSearchParams();
    for (const [key, value] of new FormData(form)) if (String(value).trim()) params.set(key, String(value).trim());
    if (!emptyAllowed && ![...params.keys()].some(k => k !== "text")) {
      state.applied = null;
      results.replaceChildren(node("p", "Enter a composer, work, artist, instrument or role above, then search.", "message"));
      by(`${kind}-count`).textContent = "No search yet.";
      by(`${kind}-pages`).hidden = true;
      by(`${kind}-select-all`).disabled = true;
      return;
    }
    sourceToggles.apply(params);
    const [sort] = [by(`${kind}-sort`).value];
    params.set("sort", sort);
    params.set("page", state.page);
    params.set("limit", by(`${kind}-limit`).value);
    by(`${kind}-count`).textContent = "Searching…";
    results.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(api(`${endpoint}?${params}`), {signal: active.signal});
      if (!response.ok) throw new Error(response.status === 503
        ? "The record review XML files were not found. Check their paths in collections.json, then reload."
        : "The record review archive could not be read. Check the server log and try again.");
      const data = await response.json();
      if (active !== state.controller) return;
      state.applied = params;
      state.page = data.page;
      showArchiveStatus(data);
      const pages = Math.max(1, Math.ceil(data.total / data.limit));
      const first = data.total ? (data.page - 1) * data.limit + 1 : 0;
      by(`${kind}-count`).textContent = data.total
        ? `${format.format(first)}–${format.format(Math.min(data.page * data.limit, data.total))} of ${countLabel(kind, data)}`
        : "Nothing matches.";
      results.replaceChildren(...data.rows.map(render));
      if (!data.total) results.append(node("p", "Try a broader term or clear one of the filters.", "message"));
      by(`${kind}-select-all`).disabled = !data.textMatches;
      by(`${kind}-select-all`).textContent = data.textMatches
        ? `Select all ${plural(data.textMatches, "matching review")} with text` : "Select all matching reviews with text";
      by(`${kind}-pages`).hidden = pages < 2;
      by(`${kind}-prev`).disabled = data.page <= 1;
      by(`${kind}-next`).disabled = data.page >= pages;
      by(`${kind}-page`).textContent = `Page ${format.format(data.page)} of ${format.format(pages)}`;
      if (jump) by(`${kind}-heading`).scrollIntoView({block: "start"});
    } catch (err) {
      if (active !== state.controller || err.name === "AbortError") return;
      state.applied = null;
      by(`${kind}-count`).textContent = "Archive unavailable";
      by(`${kind}-pages`).hidden = true;
      const msg = node("p", err.message, "message");
      msg.setAttribute("role", "alert");
      results.replaceChildren(msg);
    } finally {
      if (active === state.controller) results.removeAttribute("aria-busy");
    }
  }
  form.addEventListener("submit", event => {event.preventDefault(); state.page = 1; load();});
  form.addEventListener("reset", () => setTimeout(() => {state.page = 1; load();}, 0));
  for (const id of [`${kind}-sort`, `${kind}-limit`]) by(id).addEventListener("change", () => {state.page = 1; load();});
  by(`${kind}-prev`).addEventListener("click", () => {state.page--; load(true);});
  by(`${kind}-next`).addEventListener("click", () => {state.page++; load(true);});
  by(`${kind}-select-all`).addEventListener("click", async () => {
    if (!state.applied) return;
    const button = by(`${kind}-select-all`);
    const params = new URLSearchParams(state.applied);
    params.set("selection", "text");
    button.disabled = true;
    try {
      const response = await fetch(api(`${endpoint}?${params}`));
      if (!response.ok) throw new Error();
      const {ids} = await response.json();
      ids.forEach(id => selection.add(id));
      saveSelection();
    } catch {
      by("selection-status").textContent = "Could not select the matching reviews. Try again.";
    } finally {
      button.disabled = false;
    }
  });
  state.load = load;
  state.form = form;
  return state;
}

function countLabel(kind, data) {
  if (kind === "cd") return data.total === data.totalRecords ? `${format.format(data.total)} reviews` : `${format.format(data.total)} matching reviews`;
  return `${plural(data.total, "work entry", "work entries")} in ${plural(data.reviewMatches, "review")}`;
}
let worksTimer = null;
function showArchiveStatus(data) {
  const parts = [`${format.format(data.totalRecords)} reviews`, `${format.format(data.textCount)} with text`,
                 data.worksLoading ? "works and performers still loading…"
                                   : `${format.format(data.creditCount)} work/artist entries`];
  if (data.sources) fillSources(data.sources);   // the source buttons need not wait for the suggestions
  // CD Search answers before the work credits are read; show the composer lines once they are.
  clearTimeout(worksTimer);
  if (data.worksLoading) worksTimer = setTimeout(() => cd.load(), 4000);
  by("archive-status").textContent = parts.join(" · ") + (data.warnings.length ? " — " + data.warnings.join(" ") : "");
  by("archive-status").classList.toggle("warning", data.warnings.length > 0);
}

function readButton(id, title, hasText) {
  const button = node("button", hasText ? "Read review" : "Details", "local-read");
  button.type = "button";
  button.setAttribute("aria-label", `${hasText ? "Read review" : "Details"}: ${title}`);
  button.addEventListener("click", () => openReview(id));
  return button;
}
function titleLink(id, text) {
  const button = node("button", text, "title-link");
  button.type = "button";
  button.title = "Open the review";
  button.addEventListener("click", () => openReview(id));
  return button;
}
function factsLine(values) {
  return values.filter(Boolean).join(" · ");
}
// "BBC Music Magazine ★★★★☆" (the star rating only where the magazine gives one)
function stars(rating) {
  const n = Number(rating);
  return Number.isInteger(n) && n >= 1 && n <= 5 ? "★".repeat(n) + "☆".repeat(5 - n) : "";
}
function sourceBadge(source, rating) {
  const badge = node("div", source || "", "result-source");
  const shown = stars(rating);
  if (shown) {
    const span = node("span", shown, "stars");
    span.title = `${rating} of 5 stars`;
    badge.append(document.createTextNode(" "), span);
  }
  return badge;
}
function whenLabel(row) {
  return row.issueLabel || "Issue not recorded";
}

function coverUrl(id, version, thumb) {
  return api(`cover/${encodeURIComponent(id)}?v=${encodeURIComponent(version)}${thumb ? "&size=thumb" : ""}`);
}
function coverThumb(row, title) {
  const box = node("div", "", "cover-thumb");
  if (!row.cover) {
    box.classList.add("empty");
    box.setAttribute("aria-hidden", "true");
    return box;
  }
  const img = document.createElement("img");
  img.loading = "lazy";
  img.decoding = "async";
  img.alt = `Cover: ${title}`;
  img.src = coverUrl(row.id, row.cover, true);
  img.addEventListener("error", () => {box.classList.add("empty"); img.remove();});
  box.append(img);
  return box;
}

function renderCd(row) {
  const title = row.title || "(Untitled)";
  const el = node("article", "", "result g-result");
  const side = node("div", "", "result-details");
  side.append(node("div", whenLabel(row), "result-date"), sourceBadge(row.source, row.rating), selectBox(row.id, row.hasText, title));
  const copy = node("div");
  const heading = node("h3");
  heading.append(titleLink(row.id, title));
  copy.append(heading);
  if (row.artists) copy.append(node("p", row.artists, "byline"));
  const facts = factsLine([row.label, row.catalogue_number, row.author && `Reviewed by ${row.author}`]);
  if (facts) copy.append(node("p", facts, "reviewed"));
  if (row.workCount) {
    const works = node("p", "", "reviewed");
    works.append(node("span", `${plural(row.workCount, "work")}: `),
                 document.createTextNode(row.composers.join(", ") || "composers not listed"));
    copy.append(works);
  }
  el.append(side, coverThumb(row, title), copy, readButton(row.id, title, row.hasText));
  return el;
}

function creditText(credit) {
  const extra = [credit.instrument, credit.singing_role].filter(Boolean).join(", ");
  return credit.artist + (extra ? ` (${extra})` : "");
}
function renderWork(group) {
  const cd = group.cdTitle || "(Untitled)";
  const el = node("article", "", "result g-result");
  const side = node("div", "", "result-details");
  side.append(node("div", whenLabel(group), "result-date"), sourceBadge(group.source, group.rating));
  if (group.known) side.append(selectBox(group.reviewId, group.hasText, cd));
  const copy = node("div");
  if (group.composer) copy.append(node("p", group.composer, "byline"));
  copy.append(node("h3", group.composition || "(Work not named)"));
  const list = node("ul", "", "credit-list");
  for (const credit of group.credits) {
    const item = node("li", creditText(credit) || "(Artist not named)");
    if (credit.match) item.className = "match";
    list.append(item);
  }
  copy.append(list);
  const facts = node("p", "", "reviewed");
  const rest = factsLine([group.label, group.author && `reviewed by ${group.author}`]);
  facts.append(node("span", "On: "), group.known ? titleLink(group.reviewId, cd) : document.createTextNode(cd));
  if (rest) facts.append(document.createTextNode(` · ${rest}`));
  copy.append(facts);
  el.append(side, copy);
  if (group.known) el.append(readButton(group.reviewId, cd, group.hasText));
  return el;
}

const cd = makePanel("cd", "cds", renderCd, true);
const work = makePanel("work", "works", renderWork, false);

// ---------- Mode tabs ----------
function showMode(mode, focus = false) {
  const tabs = {cd: by("tab-cd"), work: by("tab-work")};
  for (const [key, tab] of Object.entries(tabs)) {
    const on = key === mode;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    by(`panel-${key}`).hidden = !on;
  }
  if (focus) tabs[mode].focus();
  history.replaceState(null, "", "#" + mode);
  const panel = mode === "cd" ? cd : work;
  if (!panel.loaded) {panel.loaded = true; panel.load();}
}
by("tab-cd").addEventListener("click", () => showMode("cd"));
by("tab-work").addEventListener("click", () => showMode("work"));
document.querySelector(".mode-tabs").addEventListener("keydown", event => {
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    showMode(by("tab-cd").getAttribute("aria-selected") === "true" ? "work" : "cd", true);
    event.preventDefault();
  }
});

function searchWorks(field, value, composition) {
  work.form.reset();
  work.form.elements[field].value = value;
  if (composition) {                 // this very work, from a review's work list
    work.form.elements.composition.value = composition;
    work.form.elements.composition_exact.value = "1";
  }
  if (field === "composer") loadCompositions();
  by("article-reader").close();
  showMode("work");
  setTimeout(() => {work.page = 1; work.load();}, 0);
}

// ---------- Review reader ----------
const safeTags = new Set(["a", "b", "blockquote", "br", "cite", "code", "del", "em", "h2", "h3", "h4", "h5", "h6",
  "hr", "i", "li", "ol", "p", "pre", "q", "s", "small", "span", "strong", "sub", "sup", "u", "ul"]);
const dropTags = new Set(["audio", "embed", "iframe", "img", "noembed", "noscript", "object", "picture", "plaintext",
  "script", "style", "svg", "template", "video", "xmp"]);
function paragraph(html) {
  // Parse in an inert template and copy only safe elements and text into the page.
  const template = document.createElement("template");
  template.innerHTML = html;
  const root = document.createElement("p");
  const pending = [[template.content.firstChild, root]];
  while (pending.length) {
    const [item, parent] = pending.pop();
    if (!item) continue;
    if (item.nextSibling) pending.push([item.nextSibling, parent]);
    if (item.nodeType === Node.TEXT_NODE) {parent.append(item.data); continue;}
    if (item.nodeType !== Node.ELEMENT_NODE || dropTags.has(item.localName)) continue;
    let target = parent;
    const tag = item.localName;
    if (tag === "a") {
      try {
        const url = new URL(item.getAttribute("href") || "", location.href);
        if (/^https?:$/.test(url.protocol) && url.origin !== location.origin) {
          target = document.createElement("a");
          target.href = url.href;
          target.target = "_blank";
          target.rel = "noopener noreferrer";
        }
      } catch { /* keep only the link text */ }
    } else if (safeTags.has(tag) && tag !== "p") {
      target = document.createElement(tag);
    }
    if (target !== parent) parent.append(target);
    if (item.firstChild) pending.push([item.firstChild, target]);
  }
  return root;
}

// The MusicBrainz release this review was matched to (mb_match.py), with its works and composers.
function renderMusicBrainz(mb, ownWorksComplete) {
  const box = by("article-mb");
  box.hidden = !mb;
  if (!mb) return;
  const line = by("article-mb-release");
  line.replaceChildren();
  const link = node("a", mb.title || "Release");
  link.href = `https://musicbrainz.org/release/${encodeURIComponent(mb.release)}`;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  line.append(link);
  const facts = factsLine([[mb.labels.join(" / "), mb.catnos.join(", ")].filter(Boolean).join(" "),
                           mb.formats.join(", "), mb.date, mb.barcode && `barcode ${mb.barcode}`]);
  if (facts) line.append(document.createTextNode(` · ${facts}`));
  if (mb.releaseGroup) {
    const group = node("a", "all issues");
    group.href = `https://musicbrainz.org/release-group/${encodeURIComponent(mb.releaseGroup)}`;
    group.target = "_blank";
    group.rel = "noopener noreferrer";
    line.append(document.createTextNode(" · "), group);
  }
  if (mb.confidence !== "strong") {
    const warn = node("span", "probable match: only the catalogue number and some performers agree", "credit-names");
    line.append(warn);
  }
  const works = by("article-mb-works");
  const list = works.querySelector("ul");
  list.replaceChildren();
  for (const [title, composers] of mb.works) {
    const item = node("li");
    if (composers) {
      const first = composers.split(", ")[0];
      const who = node("button", composers, "link-button");
      who.type = "button";
      who.title = `Find works by ${first}`;
      who.addEventListener("click", () => searchWorks("composer", first));
      item.append(who, document.createTextNode(" – "));
    }
    item.append(node("span", title));
    list.append(item);
  }
  const more = mb.workCount > mb.works.length ? ` (first ${mb.works.length} of ${mb.workCount})` : "";
  works.querySelector("summary").textContent = `Works on this release${more}`;
  works.open = false;
  // The review's own works list wins; MusicBrainz only fills gaps.
  works.hidden = !mb.works.length || ownWorksComplete;
}

async function openReview(id) {
  bodyRequest?.abort();
  const active = bodyRequest = new AbortController();
  const dialog = by("article-reader");
  current = {id};
  for (const key of ["article-title", "article-artists", "article-meta", "article-source"]) by(key).textContent = "";
  by("reader-source").textContent = "RECORD REVIEW";
  by("article-works").hidden = true;
  by("article-related").hidden = true;
  by("article-mb").hidden = true;
  by("article-cover-box").hidden = true;
  by("article-cover").removeAttribute("src");
  by("wrong-cover").disabled = false;
  by("article-text").replaceChildren();
  by("article-status").textContent = "Loading the review…";
  by("reader-select").disabled = true;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  try {
    const response = await fetch(api(`review?id=${encodeURIComponent(id)}`), {signal: active.signal});
    if (!response.ok) throw new Error(response.status === 404
      ? "This review is no longer in the archive. Search again to refresh the results."
      : "The review could not be read. Check the server log.");
    const data = await response.json();
    if (active !== bodyRequest) return;
    const r = data.review;
    current = {id, hasText: r.hasText};
    by("article-title").textContent = r.title || "(Untitled)";
    by("article-artists").textContent = r.artists;
    by("article-meta").textContent = factsLine([r.label, r.catalogue_number, r.issueLabel, r.author && `Reviewed by ${r.author}`]);
    by("reader-source").textContent = `${(r.source || "Record").toUpperCase()} REVIEW`;
    const origin = by("article-source");
    origin.append(document.createTextNode(r.source || ""));
    if (stars(r.rating)) origin.append(document.createTextNode(" · "), node("span", stars(r.rating), "stars"));
    if (/^https:\/\//.test(r.url || "")) {
      const link = node("a", "Original review online");
      link.href = r.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      origin.append(document.createTextNode(" · "), link);
    }
    if (r.cover) {
      const cover = by("article-cover");
      cover.alt = `Cover: ${r.title || "untitled recording"}`;
      cover.onload = () => {if (current?.id === id) by("article-cover-box").hidden = false;};
      cover.onerror = () => {by("article-cover-box").hidden = true;};
      cover.src = coverUrl(id, r.cover, false);
    }
    const list = by("article-works").querySelector("ul");
    list.replaceChildren();
    for (const w of data.works) {
      const item = node("li");
      if (w.composer) {
        const link = node("button", w.composer, "link-button");
        link.type = "button";
        link.title = `Find works by ${w.composer}`;
        link.addEventListener("click", () => searchWorks("composer", w.composer));
        item.append(link, document.createTextNode(" – "));
      }
      if (w.composition) {
        const title = node("button", w.composition, "link-button work-link");
        title.type = "button";
        title.title = "Find all reviews of this work";
        title.addEventListener("click", () => searchWorks("composer", w.composer, w.composition));
        item.append(title);
      } else item.append(node("strong", "(Work not named)"));
      const people = w.credits.map(creditText).filter(Boolean);
      if (people.length) item.append(node("span", people.join("; "), "credit-names"));
      list.append(item);
    }
    by("article-works").hidden = !data.works.length;
    const related = by("article-related").querySelector("ul");
    related.replaceChildren();
    for (const o of data.related || []) {
      const item = node("li");
      const open = node("button", o.title || "(Untitled)", "link-button");
      open.type = "button";
      open.title = o.hasText ? "Open this review" : "Open this entry (no text imported)";
      open.addEventListener("click", () => openReview(o.id));
      item.append(open, document.createTextNode(" – "), node("strong", o.source),
        node("span", factsLine([o.author && `Reviewed by ${o.author}`, o.issueLabel]), "credit-names"));
      if (stars(o.rating)) item.append(document.createTextNode(" · "), node("span", stars(o.rating), "stars"));
      if (o.via === "musicbrainz") {
        const note = node("span", `same recording per MusicBrainz${o.catno ? `, ${o.catno}` : ""}`, "credit-names");
        note.title = "Linked through the MusicBrainz release group (reissue, other format or other catalogue-number spelling)";
        item.append(note);
      }
      related.append(item);
    }
    by("article-related").hidden = !(data.related || []).length;
    renderMusicBrainz(data.musicbrainz,
      data.works.length > 0 && data.works.every(w => w.composition));
    by("reader-select").disabled = !r.hasText;
    by("reader-select").checked = selection.has(id);
    if (data.paragraphs) {
      by("article-text").replaceChildren(...data.paragraphs.map(paragraph));
      by("article-status").textContent = "";
    } else {
      by("article-status").textContent = r.hasText
        ? "The review text is out of step with the metadata. Re-run the converter for a matching set."
        : "No text was imported for this review.";
    }
  } catch (err) {
    if (active !== bodyRequest || err.name === "AbortError") return;
    by("article-status").textContent = err.message;
  }
}
by("reader-select").addEventListener("change", () => {
  if (!current) return;
  by("reader-select").checked ? selection.add(current.id) : selection.delete(current.id);
  saveSelection();
});
by("close-article").addEventListener("click", () => by("article-reader").close());

// "CD-Cover falsch": the server moves the cover file aside and marks the review in
// gramophone_covers_status.json, so the cover downloader looks for a new one.
by("wrong-cover").addEventListener("click", async () => {
  if (!current) return;
  const id = current.id, button = by("wrong-cover");
  if (!confirm("CD-Cover löschen und als falsch markieren?")) return;
  button.disabled = true;
  try {
    const response = await fetch(api(`cover/${encodeURIComponent(id)}/wrong`), {
      method: "POST", headers: {"X-Content-Viewer": "cover-wrong"}});
    if (!response.ok) throw new Error();
    if (current?.id === id) {
      by("article-cover-box").hidden = true;
      by("article-cover").removeAttribute("src");
    }
    const marker = `/cover/${encodeURIComponent(id)}?`;
    for (const img of document.querySelectorAll(".cover-thumb img")) {
      if (img.getAttribute("src").includes(marker)) {img.parentElement.classList.add("empty"); img.remove();}
    }
  } catch {
    button.disabled = false;
    alert("Das Cover konnte nicht gelöscht werden. Bitte das Server-Log prüfen.");
  }
});
by("article-reader").addEventListener("close", () => {bodyRequest?.abort(); current = null;});

// ---------- EPUB export ----------
const epubDialog = by("epub-export");
function clearDownload() {
  by("download-epub").hidden = true;
  by("download-epub").removeAttribute("href");
}
by("open-epub").addEventListener("click", () => {
  if (!selection.size) return;
  clearDownload();
  by("epub-status").textContent = "";
  by("epub-scope").textContent = `${plural(selection.size, "selected review")}, one chapter each.`;
  epubDialog.showModal();
  by("epub-filename").select();
});
by("close-epub").addEventListener("click", () => epubDialog.close());
epubDialog.addEventListener("cancel", event => {if (epubBusy) event.preventDefault();});
epubDialog.addEventListener("close", clearDownload);
by("epub-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (epubBusy) return;
  const filename = by("epub-filename").value.trim(), status = by("epub-status");
  if (!filename) {status.textContent = "Enter a filename."; return;}
  clearDownload();
  epubBusy = true;
  const controls = ["epub-filename", "epub-order", "build-epub", "close-epub"];
  controls.forEach(id => by(id).disabled = true);
  status.textContent = "Building the EPUB from your local reviews…";
  try {
    const response = await fetch(api("gramophone-epub"), {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Content-Viewer": "gramophone-epub"},
      body: JSON.stringify({filename, ids: [...selection], sort: by("epub-order").value})
    });
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      throw new Error(error?.error || "The EPUB could not be built. Check the server log.");
    }
    const {url} = await response.json();
    by("download-epub").href = url;
    by("download-epub").hidden = false;
    status.textContent = "The EPUB is ready to download.";
    by("download-epub").focus();
  } catch (err) {
    status.textContent = err.message;
  } finally {
    epubBusy = false;
    controls.forEach(id => by(id).disabled = false);
  }
});
by("download-epub").addEventListener("click", () => setTimeout(() => {
  clearDownload();
  by("epub-status").textContent = "Download requested. To download again, build the EPUB again.";
}, 0));

// ---------- Start ----------
async function loadFacets() {
  if (facetsLoaded) return;
  facetsLoaded = true;
  try {
    const response = await fetch(api("facets"));
    if (!response.ok) return;
    const data = await response.json();
    for (const [key, values] of Object.entries(data)) {
      if (key === "issue") { fillIssuePicker(values); continue; }
      if (key === "source") { fillSources(values); continue; }
      const list = by(`list-${key}`);
      if (list) list.replaceChildren(...values.map(value => new Option(value)));
    }
  } catch { /* suggestions are optional */ }
}

function fillSources(names) {
  sourceToggles.set(names);
  by("source-names").textContent = names.length > 1
    ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names[0] || "";
}

// Issue picker: a month and a year menu instead of one long suggestion list (browsers cut those off
// at about 512 entries). The two make up the "issue" parameter: "June 1986" finds that issue,
// "1986" every 1986 issue, "June" every June issue, "Awards" every Awards issue.
const issueMonthsByYear = new Map();   // year -> set of month names ("Awards" included) in the archive
function fillIssuePicker(labels) {
  issueMonthsByYear.clear();
  for (const label of labels) {
    const match = /^(.+) (\d{4})$/.exec(label);
    if (!match) continue;
    if (!issueMonthsByYear.has(match[2])) issueMonthsByYear.set(match[2], new Set());
    issueMonthsByYear.get(match[2]).add(match[1]);
  }
  const year = by("issue-year"), chosen = year.value;
  const years = [...issueMonthsByYear.keys()].sort().reverse();
  year.replaceChildren(new Option("Any year", ""), ...years.map(y => new Option(y)));
  year.value = years.includes(chosen) ? chosen : "";
  limitIssueMonths();
}
function limitIssueMonths() {
  const months = issueMonthsByYear.get(by("issue-year").value);
  for (const option of by("issue-month").options) option.disabled = Boolean(option.value && months && !months.has(option.value));
  if (by("issue-month").selectedOptions[0]?.disabled) by("issue-month").value = "";
}
by("issue-year").addEventListener("change", limitIssueMonths);
cd.form.addEventListener("reset", () => setTimeout(limitIssueMonths, 0));
cd.form.addEventListener("formdata", event => {
  const issue = [by("issue-month").value, by("issue-year").value].filter(Boolean).join(" ");
  if (issue) event.formData.set("issue", issue);
});
// Composition suggestions follow the chosen composer.
let compositionsFor = null, compositionsController = null;
async function loadCompositions() {
  const composer = work.form.elements.composer.value.trim();
  if (composer === compositionsFor) return;
  compositionsFor = composer;
  compositionsController?.abort();
  const list = by("list-composition");
  list.replaceChildren();
  if (!composer) return;
  const active = compositionsController = new AbortController();
  try {
    const response = await fetch(api(`compositions?${new URLSearchParams({composer})}`), {signal: active.signal});
    if (!response.ok) return;
    const values = await response.json();
    if (active === compositionsController) list.replaceChildren(...values.map(value => new Option(value)));
  } catch { /* suggestions are optional */ }
}
for (const type of ["input", "change"]) work.form.elements.composer.addEventListener(type, loadCompositions);
// Typing in the composition field turns the exact work match from a review back into a word search.
work.form.elements.composition.addEventListener("input", () => {work.form.elements.composition_exact.value = "";});
work.form.addEventListener("reset", () => setTimeout(loadCompositions, 0));

saveSelection();
showMode(location.hash === "#work" ? "work" : "cd");
loadFacets();
