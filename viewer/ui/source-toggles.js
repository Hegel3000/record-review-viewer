"use strict";
// One toggle button per source at the top of a viewer (Book reviews, Record reviews).
// The buttons that are switched off are sent as exclude_source=…, so a saved choice works before the
// list of sources has arrived. At least one source stays on. The choice is kept per collection.
window.makeSourceToggles = function makeSourceToggles(box, storageKey, onChange) {
  let names = [];
  let off = new Set();
  try { off = new Set(JSON.parse(localStorage.getItem(storageKey) || "[]")); } catch { /* start with all on */ }

  function save() {
    try { localStorage.setItem(storageKey, JSON.stringify([...off])); } catch { /* private mode */ }
  }
  function render() {
    box.replaceChildren(...names.map(name => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "source-toggle";
      button.textContent = name;
      button.setAttribute("aria-pressed", String(!off.has(name)));
      button.title = off.has(name) ? `Show reviews from ${name}` : `Hide reviews from ${name}`;
      button.addEventListener("click", () => toggle(name, button));
      return button;
    }));
    box.hidden = names.length < 2;
  }
  function toggle(name, button) {
    if (!off.has(name) && names.filter(n => !off.has(n)).length <= 1) {
      button.classList.remove("refused");          // the last source that is on stays on
      void button.offsetWidth;
      button.classList.add("refused");
      return;
    }
    off.has(name) ? off.delete(name) : off.add(name);
    save();
    render();
    box.querySelector(`.source-toggle:nth-child(${names.indexOf(name) + 1})`)?.focus();
    onChange();
  }
  return {
    // names: the sources in the archive, in display order
    set(list) {
      if (list.length === names.length && list.every((name, i) => name === names[i])) return;
      names = [...list];
      const before = off.size;
      off = new Set([...off].filter(n => names.includes(n)));
      if (names.length && off.size >= names.length) off.clear();
      if (off.size !== before) save();
      render();
    },
    apply(params) {
      params.delete("exclude_source");
      for (const name of off) params.append("exclude_source", name);
      return params;
    },
  };
};
