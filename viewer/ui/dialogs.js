"use strict";
// Close any open modal window with a click or tap outside it (on the dimmed background).
// Uses the dialog's own "cancel" event, so a window that must stay open while it is busy
// (EPUB being built, author edit being saved) stays open, just as with the Escape key.
(() => {
  let pressedOutside = null;
  const outside = (dialog, event) => {
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
  };
  const target = event => event.target instanceof HTMLDialogElement && event.target.open ? event.target : null;
  // Require press and release outside, so selecting text inside and releasing outside does not close.
  document.addEventListener("pointerdown", event => {
    const dialog = target(event);
    pressedOutside = dialog && outside(dialog, event) ? dialog : null;
  }, true);
  document.addEventListener("click", event => {
    const dialog = target(event);
    if (!dialog || dialog !== pressedOutside || !outside(dialog, event)) return;
    pressedOutside = null;
    if (dialog.dispatchEvent(new Event("cancel", {cancelable: true}))) dialog.close();
  });
})();
