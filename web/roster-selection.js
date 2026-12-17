// Roster single-item and Shift+click range multi-selection for Grid and List views.

/**
 * Apply a single-item or Shift+click range selection to `selectedKeys`.
 *
 * When `shiftKey` is true and `lastSelectedKey` points to a selectable car in
 * `filteredRoster`, applies `checked` to every selectable car between
 * `lastSelectedKey` and `targetKey` inclusive in `filteredRoster` order,
 * skipping non-selectable cars in between. Otherwise applies `checked` to
 * `targetKey` alone.
 *
 * @param {object} opts
 * @param {Array<{ key: string }>} opts.filteredRoster
 * @param {Set<string>} opts.selectedKeys
 * @param {string | null} opts.lastSelectedKey
 * @param {string} opts.targetKey
 * @param {boolean} opts.checked
 * @param {boolean} opts.shiftKey
 * @param {(car: any) => boolean} opts.canSelect
 * @returns {{ affectedKeys: string[], lastSelectedKey: string | null }}
 */
export function applyRosterSelection({
  filteredRoster,
  selectedKeys,
  lastSelectedKey,
  targetKey,
  checked,
  shiftKey,
  canSelect,
}) {
  const targetIdx = filteredRoster.findIndex((car) => car.key === targetKey);
  if (targetIdx === -1 || !canSelect(filteredRoster[targetIdx])) {
    return { affectedKeys: [], lastSelectedKey };
  }

  const anchorIdx =
    shiftKey && lastSelectedKey != null
      ? filteredRoster.findIndex((car) => car.key === lastSelectedKey)
      : -1;
  const hasValidAnchor = anchorIdx !== -1 && canSelect(filteredRoster[anchorIdx]);

  const start = hasValidAnchor ? Math.min(anchorIdx, targetIdx) : targetIdx;
  const end = hasValidAnchor ? Math.max(anchorIdx, targetIdx) : targetIdx;
  const nextChecked = Boolean(checked);
  const affectedKeys = [];

  for (let i = start; i <= end; i++) {
    const car = filteredRoster[i];
    if (!canSelect(car)) continue;
    if (nextChecked) selectedKeys.add(car.key);
    else selectedKeys.delete(car.key);
    affectedKeys.push(car.key);
  }

  return { affectedKeys, lastSelectedKey: targetKey };
}

/**
 * Update affected `[data-key]` elements in place without re-rendering the view.
 *
 * @param {Element} rosterView
 * @param {string[]} affectedKeys
 * @param {boolean} checked
 */
export function syncRosterSelectionDom(rosterView, affectedKeys, checked) {
  if (!affectedKeys.length) return;
  const targets = new Set(affectedKeys);
  const nextChecked = Boolean(checked);
  for (const el of rosterView.querySelectorAll("[data-key]")) {
    const key = el.dataset.key;
    if (!targets.has(key)) continue;
    const chk = el.querySelector(".row-chk");
    if (chk && !chk.disabled) chk.checked = nextChecked;
    el.classList.toggle("row-selected", nextChecked);
  }
}

/**
 * Wire pointer click, Shift+click range selection, text-selection prevention,
 * row actions, and keyboard checkbox `change` handling on `rosterView`.
 *
 * @param {object} opts
 * @param {Element} opts.rosterView
 * @param {{ filteredRoster: Array<{ key: string }>, selectedKeys: Set<string>, lastSelectedKey: string | null }} opts.state
 * @param {(car: any) => boolean} opts.canSelect
 * @param {() => void} [opts.onSelectionChange]
 * @param {(action: string, key: string) => void} [opts.onRowAction]
 */
export function wireRosterSelection({
  rosterView,
  state,
  canSelect,
  onSelectionChange,
  onRowAction,
}) {
  let handledClickChk = null;

  function applyInteraction(key, checked, shiftKey) {
    const nextChecked = Boolean(checked);
    const { affectedKeys, lastSelectedKey } = applyRosterSelection({
      filteredRoster: state.filteredRoster,
      selectedKeys: state.selectedKeys,
      lastSelectedKey: state.lastSelectedKey,
      targetKey: key,
      checked: nextChecked,
      shiftKey: Boolean(shiftKey),
      canSelect,
    });
    state.lastSelectedKey = lastSelectedKey;
    if (affectedKeys.length) {
      syncRosterSelectionDom(rosterView, affectedKeys, nextChecked);
      onSelectionChange?.();
    }
  }

  // Prevent browser blue text selection when Shift+clicking selectable cards/rows.
  rosterView.addEventListener("mousedown", (e) => {
    if (!e.shiftKey) return;
    const item = e.target?.closest?.("[data-key]");
    if (!item || e.target.closest(".row-actions, button")) return;
    const chk = item.querySelector(".row-chk");
    if (!chk || chk.disabled) return;
    e.preventDefault();
  });

  // Handle pointer clicks (card/row, label.card-check, or .row-chk directly) so
  // Shift state is preserved without double-toggling or synthetic chk.click().
  rosterView.addEventListener("click", (e) => {
    const item = e.target?.closest?.("[data-key]");
    if (!item) return;

    const button = e.target.closest("button[data-act]");
    if (button) {
      onRowAction?.(button.dataset.act, item.dataset.key);
      return;
    }
    if (e.target.closest(".row-actions, button")) return;

    const directChk = e.target.closest(".row-chk");
    if (directChk) {
      if (directChk.disabled) return;
      handledClickChk = directChk;
      queueMicrotask(() => {
        if (handledClickChk === directChk) handledClickChk = null;
      });
      applyInteraction(item.dataset.key, directChk.checked, e.shiftKey);
      return;
    }

    const chk = item.querySelector(".row-chk");
    if (!chk || chk.disabled) return;
    if (e.target.closest("label.card-check")) {
      e.preventDefault();
    }
    applyInteraction(item.dataset.key, !chk.checked, e.shiftKey);
  });

  // Preserve keyboard Space / assistive-tech `change` events on `.row-chk`.
  rosterView.addEventListener("change", (e) => {
    const chk = e.target?.closest?.(".row-chk");
    if (!chk) return;
    if (handledClickChk === chk) {
      handledClickChk = null;
      return;
    }
    if (chk.disabled) return;
    const item = chk.closest("[data-key]");
    if (!item) return;
    applyInteraction(item.dataset.key, chk.checked, false);
  });
}
