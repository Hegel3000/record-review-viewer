"use strict";
// Serif and sans-serif font and colour palette choice, shared by the library page and every collection page.
// The choice is kept in this browser (localStorage) and applied by setting --serif / --sans and
// <html data-palette="…"> (the palettes are defined in palettes.css).
const FONT_CHOICES = {
  serif: {
    source: ["Source Serif", '"Source Serif 4",Georgia,serif'],
    charter: ["Charter", 'Charter,"Bitstream Charter","Sitka Text",Cambria,Georgia,serif'],
    iowan: ["Iowan Old Style", '"Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif'],
    palatino: ["Palatino", 'Palatino,"Palatino Linotype","Book Antiqua",Georgia,serif'],
    baskerville: ["Baskerville", 'Baskerville,"Baskerville Old Face","Libre Baskerville",Georgia,serif'],
    georgia: ["Georgia", "Georgia,serif"]
  },
  sans: {
    source: ["Source Sans", '"Source Sans 3",system-ui,sans-serif'],
    system: ["System (San Francisco)", 'system-ui,-apple-system,"Segoe UI",Roboto,sans-serif'],
    helvetica: ["Helvetica", '"Helvetica Neue",Helvetica,Arial,sans-serif'],
    avenir: ["Avenir", '"Avenir Next",Avenir,"Segoe UI",sans-serif'],
    gill: ["Gill Sans", '"Gill Sans","Gill Sans MT",Calibri,sans-serif'],
    verdana: ["Verdana", "Verdana,Geneva,sans-serif"]
  }
};
const PALETTE_CHOICES = {
  library: "Library (green)",
  mondrian: "Mondrian",
  sepia: "Sepia",
  night: "Night"
};
function readPalette() {
  let value = null;
  try { value = localStorage.getItem("palette"); } catch { /* storage unavailable */ }
  return PALETTE_CHOICES[value] ? value : "library";
}
function applyPalette() {
  const value = readPalette();
  if (value === "library") document.documentElement.removeAttribute("data-palette");
  else document.documentElement.dataset.palette = value;
}
function readFontChoice(kind) {
  let value = null;
  try { value = localStorage.getItem("font-" + kind); } catch { /* storage unavailable */ }
  return FONT_CHOICES[kind][value] ? value : "source";
}
function applyFontChoices() {
  for (const kind of ["serif", "sans"]) {
    document.documentElement.style.setProperty("--" + kind, FONT_CHOICES[kind][readFontChoice(kind)][1]);
  }
}
function savePalette(value) {
  try { localStorage.setItem("palette", value); } catch { /* storage unavailable */ }
  applyPalette();
  for (const frame of document.querySelectorAll("iframe")) {
    try { frame.contentWindow.applyPalette?.(); } catch { /* not ready yet */ }
  }
}
function saveFontChoice(kind, value) {
  try { localStorage.setItem("font-" + kind, value); } catch { /* storage unavailable */ }
  applyFontChoices();
  // Collection pages open in frames on the library page; update them right away.
  for (const frame of document.querySelectorAll("iframe")) {
    try { frame.contentWindow.applyFontChoices?.(); } catch { /* not ready yet */ }
  }
}
applyFontChoices();
applyPalette();
window.addEventListener("storage", event => {
  if (event.key === "font-serif" || event.key === "font-sans") applyFontChoices();
  if (event.key === "palette") applyPalette();
});
