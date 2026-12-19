"use strict";
// The website's stand-in for the viewer's server. The archive is decrypted in this browser after the
// password is typed; gramophone.js then calls the same /api/ addresses as the local server, and this
// file answers them from memory, with the same rules as search_query.py and gramophone_archive.py.
(() => {
  const realFetch = window.fetch.bind(window);
  let db = null, key = null, base = "";
  let unlocked;
  const ready = new Promise(resolve => { unlocked = resolve; });

  // ---------- Password and decryption ----------
  class PasswordError extends Error {}

  async function download(name) {
    const response = await realFetch(base + name);
    if (!response.ok) throw new Error("A part of the archive could not be downloaded. Reload the page.");
    return new Uint8Array(await response.arrayBuffer());
  }

  async function open(name, bytes) {
    let plain;
    try {
      plain = await crypto.subtle.decrypt(
        {name: "AES-GCM", iv: bytes.subarray(0, 12), additionalData: new TextEncoder().encode(name)},
        key, bytes.subarray(12));
    } catch {
      throw new PasswordError("That password does not open the archive.");
    }
    return new Response(new Blob([plain]).stream().pipeThrough(new DecompressionStream("gzip")));
  }

  async function unlock(password, progress) {
    if (!crypto.subtle) throw new Error("This browser cannot open the archive here. Use the https:// address.");
    const info = await (await realFetch("data/key.json", {cache: "no-store"})).json();
    const salt = Uint8Array.from(atob(info.salt), c => c.charCodeAt(0));
    const material = await crypto.subtle.importKey("raw", new TextEncoder().encode(password.normalize("NFC")),
      "PBKDF2", false, ["deriveKey"]);
    key = await crypto.subtle.deriveKey({name: "PBKDF2", salt, iterations: info.rounds, hash: "SHA-256"},
      material, {name: "AES-GCM", length: 256}, false, ["decrypt"]);
    base = `data/${info.build}/`;
    progress(`Downloading the search tables (${Math.round(info.download / 1e6)} MB) …`);
    const [indexBytes, columnBytes] = await Promise.all([download("index.enc"), download("columns.enc")]);
    progress("Opening …");
    const index = await (await open("index.enc", indexBytes)).json();
    const buffer = await (await open("columns.enc", columnBytes)).arrayBuffer();
    return prepare(index, buffer);
  }

  function prepare(index, buffer) {
    const col = {};
    for (const [name, [start, length]] of Object.entries(index.columns)) {
      col[name] = new Int32Array(buffer, start * 4, length);
    }
    const folded = index.folded.map((f, i) => (f === 0 ? index.strings[i] : f));
    index.folded = null;
    const reviews = index.ids.length;
    return {
      ...index, folded, col, reviews,
      number: new Map(index.ids.map((id, n) => [id, n])),
      lowerIds: index.ids.map(id => fold(id)),
      byReview: rows(col.c_review, reviews + index.orphans.length),
      byGroup: rows(col.c_group, index.groups),
    };
  }

  // For each owner 0 … count-1, the credit rows that name it (in their original order).
  function rows(owner, count) {
    const start = new Int32Array(count + 1);
    for (let i = 0; i < owner.length; i++) start[owner[i] + 1]++;
    for (let n = 0; n < count; n++) start[n + 1] += start[n];
    const next = start.slice(0, count), list = new Int32Array(owner.length);
    for (let i = 0; i < owner.length; i++) list[next[owner[i]]++] = i;
    return n => list.subarray(start[n], start[n + 1]);
  }

  // ---------- Text rules (search_query.py, gramophone_archive.py) ----------
  const fold = text => (text || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "")
    .replace(/ß/g, "ss").split(/\s+/).filter(Boolean).join(" ");
  const QUOTES = "\"“”„‟«»";
  const TERM = new RegExp(`([+\\-]?)(?:[${QUOTES}]([^${QUOTES}]*)[${QUOTES}]?|([^\\s${QUOTES}]+))`, "g");

  function parseQuery(text) {
    const required = [], excluded = [];
    for (const m of String(text || "").slice(0, 2000).matchAll(TERM)) {
      const sign = m[1], phrase = m[2] || "", word = m[3] || "";
      if (word === "+" || word === "-") continue;
      const term = fold((phrase || !word) ? phrase : word);
      if (!term) continue;
      const target = sign === "-" ? excluded : required;
      if (!target.includes(term)) target.push(term);
    }
    return {required, excluded};
  }

  // Which of the distinct strings contain the term: one test per string, then rows only look it up.
  function containing(term) {
    const hit = new Uint8Array(db.folded.length);
    for (let i = 0; i < hit.length; i++) if (db.folded[i].includes(term)) hit[i] = 1;
    return hit;
  }

  const AWARDS = 13;
  const MONTHS = "january february march april may june july august september october november december".split(" ");
  const fullYear = digits => {
    const year = Number(digits);
    if (digits.length !== 2) return year;
    return year + (year <= new Date().getFullYear() % 100 + 1 ? 2000 : 1900);
  };
  function normalizeIssue(code) {
    const text = (code || "").split(/\s+/).filter(Boolean).join(" ");
    const two = n => String(n).padStart(2, "0");
    let m = /^(\d{4})-(\d{1,2})$/.exec(text);
    if (m && +m[2] >= 1 && +m[2] <= AWARDS) return `${m[1]}-${two(+m[2])}`;
    m = /^aw(?:ards?)?(?:\s+issue)?[^\p{L}\p{N}_]*(\d{4}|\d{2})$/iu.exec(text)
      || /^(\d{4}|\d{2})[^\p{L}\p{N}_]*aw(?:ards?)?(?:\s+issue)?$/iu.exec(text)
      || /\bawards?\b\D*(\d{4})/i.exec(text) || /(\d{4})\D*\bawards?\b/i.exec(text);
    if (m) return `${fullYear(m[1])}-${AWARDS}`;
    m = /^(\d{1,2})\s*\/\s*(\d{4}|\d{2})$/.exec(text);
    if (m && +m[1] >= 1 && +m[1] <= 12) return `${fullYear(m[2])}-${two(+m[1])}`;
    m = /^([A-Za-z]+)\.?\s+(\d{4})$/.exec(text);
    if (m) {
      const word = m[1].toLowerCase();
      const found = MONTHS.map((name, i) => [name, i + 1])
        .filter(([name]) => name === word || (word.length >= 3 && name.startsWith(word)));
      if (found.length === 1) return `${m[2]}-${two(found[0][1])}`;
    }
    return code || "";
  }
  function yearRange(value) {
    const m = /^\s*(\d{4})\s*(?:[-–—/]\s*(\d{4}|\d{2})\s*)?$/.exec(value || "");
    if (!m) return null;
    const start = Number(m[1]);
    if (m[2] === undefined) return [start, start];
    let end = Number(m[2]);
    if (m[2].length === 2) {
      end += Math.floor(start / 100) * 100;
      if (end < start) end += 100;
    }
    return start <= end ? [start, end] : [end, start];
  }
  function issueFilter(value) {
    const text = (value || "").trim();
    if (!text) return null;
    const code = normalizeIssue(text);
    return /^\d{4}-\d{2}$/.test(code) ? {code} : {words: fold(text).split(" ").filter(Boolean)};
  }
  function sourceTest(args) {
    const wanted = (args.get("source") || "").trim();
    const excluded = new Set(args.getAll("exclude_source"));
    if (!wanted && !excluded.size) return null;
    return name => (!wanted || (name || db.main) === wanted) && !excluded.has(name || db.main);
  }

  const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const CD_FILTERS = ["title", "artists", "label", "author", "catalogue_number"];
  const CD_QUERY = ["title", "artists", "label", "issue", "catalogue_number", "author"];
  const WORK_FILTERS = ["composer", "composition", "artist", "instrument", "singing_role", "cd_title"];
  const CD_SORTS = ["issue", "title", "artists", "label", "author", "catalogue_number"];
  const WORK_SORTS = ["composer", "composition", "cd_title", "issue"];

  const sortParam = (args, fallback, allowed) => {
    const value = args.get("sort") || fallback;
    const at = value.indexOf(":");
    let sort = at < 0 ? value : value.slice(0, at);
    if (!allowed.includes(sort)) sort = allowed[0];
    return [sort, at < 0 ? "" : value.slice(at + 1)];
  };
  const textOf = (column, n) => db.strings[db.col[column][n]];
  const issueOf = n => db.issues[textOf("r_issue", n)];          // [label, sort key, folded label]

  // ---------- CD Search ----------
  function searchCds(args) {
    const col = db.col;
    const query = parseQuery(args.get("q"));
    const required = query.required.map(t => [t, containing(t)]);
    const excluded = query.excluded.map(t => [t, containing(t)]);
    const filters = CD_FILTERS.map(f => [f, fold(args.get(f))]).filter(([, v]) => v)
      .map(([f, v]) => [col[`r_${f}`], containing(v)]);
    const queryColumns = CD_QUERY.map(f => col[`r_${f}`]);
    const years = yearRange(args.get("year"));
    const issue = issueFilter(args.get("issue"));
    const withText = args.get("text") || "";
    const source = sourceTest(args);
    const anywhere = n => ([term, hit]) =>
      db.lowerIds[n].includes(term) || queryColumns.some(column => hit[column[n]]);
    const hits = [];
    for (let n = 0; n < db.reviews; n++) {
      if (source && !source(db.sources[col.r_source[n]])) continue;
      if (required.length || excluded.length) {
        const found = anywhere(n);
        if (!required.every(found) || excluded.some(found)) continue;
      }
      if (filters.some(([column, hit]) => !hit[column[n]])) continue;
      if (years) {
        const year = issueOf(n)[1].slice(0, 4);
        if (!/^\d+$/.test(year) || +year < years[0] || +year > years[1]) continue;
      }
      if (issue && (issue.code ? textOf("r_issue", n) !== issue.code
                               : !issue.words.every(w => issueOf(n)[2].includes(w)))) continue;
      if ((withText === "yes" && !col.r_text[n]) || (withText === "no" && col.r_text[n])) continue;
      hits.push(n);
    }
    const [sort, direction] = sortParam(args, "issue:desc", CD_SORTS);
    const sign = direction === "desc" ? -1 : 1;
    if (sort === "issue") {
      hits.sort((a, b) => sign * compare(issueOf(a)[1], issueOf(b)[1]));
      if (direction === "desc") hits.sort((a, b) => Number(!textOf("r_issue", a)) - Number(!textOf("r_issue", b)));
    } else {
      const column = col[`r_${sort}`], rank = n => col.s_rank[column[n]] || Infinity;   // empty last
      hits.sort((a, b) => sign * compare(rank(a), rank(b)));
    }
    return hits;
  }

  function worksOf(n) {
    const works = new Map();
    for (const i of db.byReview(n)) {
      const composer = textOf("c_composer", i), composition = textOf("c_composition", i);
      const id = `${composer}\n${composition}`;
      if (!works.has(id)) works.set(id, {composer, composition, credits: []});
      works.get(id).credits.push(person(i));
    }
    return [...works.values()];
  }
  const person = i => ({artist: textOf("c_artist", i), instrument: textOf("c_instrument", i),
    singing_role: textOf("c_singing_role", i)});

  function summary(n) {
    const row = {};
    for (const f of ["title", "artists", "label", "issue", "catalogue_number", "author", "rating", "url", "date"]) {
      row[f] = textOf(`r_${f}`, n);
    }
    const works = worksOf(n);
    return {...row, id: db.ids[n], source: db.sources[db.col.r_source[n]], issueLabel: issueOf(n)[0],
      hasText: Boolean(db.col.r_text[n]), workCount: works.length,
      composers: [...new Set(works.map(w => w.composer).filter(Boolean))].slice(0, 6), cover: null};
  }

  // ---------- Work Search ----------
  function searchWorks(args) {
    const col = db.col;
    const query = parseQuery(args.get("q"));
    const required = query.required.map(containing), excluded = query.excluded.map(containing);
    let filters = WORK_FILTERS.map(f => [f, fold(args.get(f))]).filter(([, v]) => v);
    const exact = args.get("composition_exact") === "1" ? fold(args.get("composition")) : "";
    if (exact) filters = filters.filter(([f]) => f !== "composition");
    filters = filters.map(([f, v]) => [col[`c_${f}`], containing(v)]);
    let same = null;
    if (exact) {
      same = Uint8Array.from(db.folded, name => Number(name === exact || (name.startsWith(exact)
        && (name.slice(exact.length).startsWith(":") || name.slice(exact.length).startsWith(", movement")))));
    }
    const columns = WORK_FILTERS.map(f => col[`c_${f}`]);
    const withText = args.get("text") || "";
    const source = sourceTest(args);
    const matched = new Map();             // group number → set of matching credit rows, in order found
    for (let i = 0; i < col.c_review.length; i++) {
      const found = hit => columns.some(column => hit[column[i]]);
      if (!required.every(found) || excluded.some(found)) continue;
      if (filters.some(([column, hit]) => !hit[column[i]])) continue;
      if (same && !same[col.c_composition[i]]) continue;
      const n = col.c_review[i], known = n < db.reviews;
      if (source && !source(known ? db.sources[col.r_source[n]] : "")) continue;
      if ((withText === "yes" && !(known && col.r_text[n])) || (withText === "no" && known && col.r_text[n])) continue;
      const group = col.c_group[i];
      if (!matched.has(group)) matched.set(group, new Set());
      matched.get(group).add(i);
    }
    const [sort, direction] = sortParam(args, "composer:asc", WORK_SORTS);
    const sign = direction === "desc" ? -1 : 1;
    const rank = col.s_rank;
    const keys = [...matched.keys()].map(group => {
      const first = db.byGroup(group)[0], n = col.c_review[first];
      const issue = n < db.reviews ? issueOf(n)[1] : "";
      const composer = rank[col.c_composer[first]], composition = rank[col.c_composition[first]];
      const value = sort === "issue" ? issue : sort === "composer" ? composer
        : sort === "composition" ? composition : rank[col.c_cd_title[first]];
      return {group, empty: Number(sort === "issue" ? !issue : !value), value, composer, composition, issue};
    });
    keys.sort((a, b) => sign * (a.empty - b.empty || compare(a.value, b.value) || a.composer - b.composer
      || a.composition - b.composition || compare(a.issue, b.issue)));
    return {groups: keys.map(k => k.group), matched};
  }

  const reviewIdOf = n => (n < db.reviews ? db.ids[n] : db.orphans[n - db.reviews]);

  function workGroup(group, hits) {
    const list = db.byGroup(group), first = list[0], n = db.col.c_review[first], known = n < db.reviews;
    const of = (column, fallback = "") => (known ? textOf(column, n) : fallback);
    return {reviewId: reviewIdOf(n), composer: textOf("c_composer", first),
      composition: textOf("c_composition", first), cdTitle: of("r_title") || textOf("c_cd_title", first),
      label: of("r_label"), author: of("r_author"), issue: of("r_issue"), issueLabel: known ? issueOf(n)[0] : "",
      source: known ? db.sources[db.col.r_source[n]] : db.main, rating: of("r_rating"), date: of("r_date"),
      hasText: Boolean(known && db.col.r_text[n]), known,
      credits: Array.from(list, i => ({...person(i), match: hits.has(i)}))};
  }

  // ---------- Review texts, MusicBrainz matches and related reviews ----------
  const chunks = new Map();               // the last few files that were opened
  async function chunkFile(name) {
    let chunk = chunks.get(name);
    if (!chunk) {
      chunk = await (await open(name, await download(name))).json();
      chunks.set(name, chunk);
      if (chunks.size > 20) chunks.delete(chunks.keys().next().value);
    }
    return chunk;
  }
  const paragraphs = async n => (await chunkFile(`t${Math.floor(n / db.chunk)}.enc`))[n % db.chunk];
  // {m: MusicBrainz match, r: [[review number, via]]} or null (build_site.review_extras); older builds have none
  const extras = async n => (db.extraChunk
    ? (await chunkFile(`x${Math.floor(n / db.extraChunk)}.enc`))[n % db.extraChunk] : null);
  const relatedReview = ([n, mb]) => ({id: db.ids[n], title: textOf("r_title", n),
    source: db.sources[db.col.r_source[n]], author: textOf("r_author", n), issueLabel: issueOf(n)[0],
    rating: textOf("r_rating", n), hasText: Boolean(db.col.r_text[n]), via: mb ? "musicbrainz" : "catalogue",
    catno: mb ? textOf("r_catalogue_number", n) : ""});

  // ---------- The /api/ addresses the viewer uses ----------
  function json(body, status = 200) {
    return new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});
  }
  const integer = (args, name, fallback) => {
    const value = args.get(name);
    return /^\s*[+-]?\d+\s*$/.test(value ?? "") ? parseInt(value, 10) : fallback;
  };
  function pageOf(items, args) {
    const limit = Math.min(100, Math.max(10, integer(args, "limit", 25)));
    const page = Math.min(Math.max(1, integer(args, "page", 1)), Math.max(1, Math.ceil(items.length / limit)));
    return {items: items.slice((page - 1) * limit, page * limit), page, limit};
  }
  const state = () => ({totalRecords: db.reviews, textCount: db.textCount, creditCount: db.col.c_review.length,
    worksLoading: false, warnings: db.warnings, sources: db.sources});

  let lastSearch = {};                    // paging through a result need not search again
  function cached(route, args, search) {
    const params = new URLSearchParams(args);
    for (const name of ["page", "limit", "selection"]) params.delete(name);
    const id = `${route}?${params}`;
    if (lastSearch.id !== id) lastSearch = {id, result: search(args)};
    return lastSearch.result;
  }

  async function answer(route, args) {
    if (route === "cds") {
      const hits = cached(route, args, searchCds);
      if (args.get("selection") === "text") return json({ids: hits.filter(n => db.col.r_text[n]).map(n => db.ids[n])});
      const {items, page, limit} = pageOf(hits, args);
      return json({rows: items.map(summary), total: hits.length, page, limit,
        textMatches: hits.reduce((sum, n) => sum + db.col.r_text[n], 0), ...state()});
    }
    if (route === "works") {
      const {groups, matched} = cached(route, args, searchWorks);
      const found = new Set(groups.map(g => db.col.c_review[db.byGroup(g)[0]]));
      const withText = [...found].filter(n => n < db.reviews && db.col.r_text[n]);
      if (args.get("selection") === "text") return json({ids: withText.map(n => db.ids[n])});
      const {items, page, limit} = pageOf(groups, args);
      return json({rows: items.map(g => workGroup(g, matched.get(g))), total: groups.length, page, limit,
        reviewMatches: found.size, textMatches: withText.length, ...state()});
    }
    if (route === "review") {
      const n = db.number.get(args.get("id") || "");
      if (n === undefined) return json({error: "Not found"}, 404);
      const [text, extra] = await Promise.all([db.col.r_text[n] ? paragraphs(n) : null, extras(n)]);
      return json({review: summary(n), works: worksOf(n), paragraphs: text,
        related: (extra?.r || []).map(relatedReview), musicbrainz: extra?.m || null});
    }
    if (route === "facets") return json(db.facets);
    if (route === "compositions") {
      const wanted = fold(args.get("composer"));
      const found = new Set();
      if (wanted) {
        const {c_composer, c_composition} = db.col;
        for (let i = 0; i < c_composer.length; i++) {
          if (c_composition[i] && db.folded[c_composer[i]] === wanted) found.add(c_composition[i]);
        }
      }
      return json([...found].sort((a, b) => db.col.s_rank[a] - db.col.s_rank[b]).map(i => db.strings[i]));
    }
    return json({error: "This is not available on the website."}, 501);
  }

  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    const match = /^\/api\/[^/]*\/([a-z-]+)$/.exec(url.pathname);
    if (!match) return realFetch(input, init);
    await ready;
    if (init.signal?.aborted) throw new DOMException("The request was aborted.", "AbortError");
    return answer(match[1], url.searchParams);
  };

  // ---------- Password window ----------
  const gate = document.getElementById("gate"), gateForm = document.getElementById("gate-form");
  const gatePassword = document.getElementById("gate-password"), gateMessage = document.getElementById("gate-message");
  const gateOpen = document.getElementById("gate-open");
  gate.addEventListener("cancel", event => event.preventDefault());   // the password window stays until it is used
  gateForm.addEventListener("submit", async event => {
    event.preventDefault();
    const password = gatePassword.value;
    if (!password) return;
    gateOpen.disabled = true;
    gateMessage.textContent = "Checking …";
    try {
      db = await unlock(password, text => { gateMessage.textContent = text; });
    } catch (err) {
      gateMessage.textContent = err.message;
      gatePassword.select();
      return;
    } finally {
      gateOpen.disabled = false;
    }
    gatePassword.value = "";
    gateMessage.textContent = "";
    gate.close();
    unlocked();
  });
  gate.showModal();
  gatePassword.focus();
})();
