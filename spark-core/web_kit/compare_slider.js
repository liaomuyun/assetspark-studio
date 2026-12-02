/* Mount with {beforeUrl, afterUrl, beforeLabel, afterLabel, meta, position}.
   position is a percentage. meta is a map of display names to measured values. */
(() => {
  "use strict";
  function element(tag, cls, text) {
    const el = document.createElement(tag);
    el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function mount(containerEl, opts = {}) {
    const root = element("figure", "spark-kit spark-compare");
    const stage = element("div", "sk-compare-stage");
    const before = element("img", "sk-before");
    const after = element("img", "sk-after");
    const left = element("span", "sk-chip sk-left");
    const right = element("span", "sk-chip sk-right");
    const divider = element("div", "sk-divider");
    divider.setAttribute("aria-hidden", "true");
    const range = element("input", "sk-range");
    range.type = "range";
    range.min = "0";
    range.max = "100";
    range.step = ".1";
    range.setAttribute("aria-label", "Comparison split position");
    const caption = element("figcaption", "sk-metrics");
    const state = {beforeLabel: "V1", afterLabel: "V2", meta: {}};
    let dragId = null;

    function split(value) {
      range.value = String(value);
      stage.style.setProperty("--sk-split", range.value + "%");
      range.setAttribute("aria-valuetext", range.value + "% " + state.beforeLabel);
    }
    function move(event) {
      const bounds = stage.getBoundingClientRect();
      if (bounds.width) split(100 * (event.clientX - bounds.left) / bounds.width);
    }
    range.addEventListener("pointerdown", event => {
      if (event.button !== 0 || dragId !== null) return;
      event.preventDefault();
      range.focus();
      dragId = event.pointerId;
      range.setPointerCapture(dragId);
      move(event);
    });
    range.addEventListener("pointermove", event => {
      if (event.pointerId === dragId) move(event);
    });
    range.addEventListener("pointerup", event => {
      if (event.pointerId === dragId) {
        move(event);
        range.releasePointerCapture(dragId);
      }
    });
    range.addEventListener("lostpointercapture", () => { dragId = null; });
    range.addEventListener("input", () => split(range.value));

    function setImages(next) {
      Object.assign(state, next);
      for (const [img, url, label, chip] of [
        [before, state.beforeUrl, state.beforeLabel, left],
        [after, state.afterUrl, state.afterLabel, right]
      ]) {
        if (url) img.src = url;
        else img.removeAttribute("src");
        img.alt = label;
        chip.textContent = label;
      }
      caption.replaceChildren();
      for (const [key, value] of Object.entries(state.meta || {})) {
        if (value == null) continue;
        const display = typeof value === "object" ? JSON.stringify(value) : String(value);
        caption.append(element("span", "sk-chip", key + " · " + display));
      }
      split(range.value);
    }
    stage.append(after, before, left, right, divider, range);
    root.append(stage, caption);
    containerEl.replaceChildren(root);
    setImages(opts);
    split(opts.position === undefined ? 50 : opts.position);
    return {setImages, destroy() { root.remove(); }};
  }
  window.SparkCompareSlider = {mount};
})();
