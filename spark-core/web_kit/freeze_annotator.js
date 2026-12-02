/* open() resolves to {close, canvas}. For WebGL without preserveDrawingBuffer,
   call open synchronously just after renderer.render(), or provide renderFrame().
   The POST body uses create_annotation_packet's snake_case parameters. */
(() => {
  "use strict";
  const colors = {blocker: "#ff486d", warn: "#ffc35a", note: "#52e0ef"};
  const badge = n => n <= 20 ? String.fromCodePoint(0x2460 + n - 1) : String(n);
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function button(text, action) {
    const node = el("button", "", text);
    node.type = "button";
    node.onclick = action;
    return node;
  }
  function select(values, title) {
    const node = el("select");
    node.setAttribute("aria-label", title);
    for (const [value, label] of values) node.add(new Option(label, value));
    return node;
  }
  async function freeze(source, renderFrame) {
    if (source instanceof HTMLCanvasElement) {
      if (renderFrame) renderFrame();
      // Snapshot before yielding. A WebGL drawing buffer can be discarded on paint.
      source = source.toDataURL("image/png");
    }
    if (typeof source === "string") {
      const img = new Image();
      img.src = source;
      source = img;
    }
    if (!(source instanceof HTMLImageElement)) throw new TypeError("Expected an image, canvas or data URL");
    if (!source.complete || !source.naturalWidth) await source.decode();
    const frame = el("canvas");
    frame.width = source.naturalWidth;
    frame.height = source.naturalHeight;
    frame.getContext("2d").drawImage(source, 0, 0);
    return frame;
  }

  async function open(opts) {
    const pose = opts.cameraPose == null ? null : JSON.parse(JSON.stringify(opts.cameraPose));
    const frame = await freeze(opts.sourceElOrDataUrl, opts.renderFrame);
    const imageData = frame.toDataURL("image/png");
    const previousFocus = document.activeElement;
    const modal = el("dialog", "spark-kit sk-modal");
    const panel = el("div", "sk-panel");
    const header = el("header", "sk-toolbar");
    const title = el("h2", "", "Freeze-frame annotation");
    const close = () => { if (modal.open) modal.close(); };
    header.append(title, el("span", "sk-asset", [opts.assetId, opts.assetVersion].filter(Boolean).join(" · ")),
      button("Close", close));
    modal.setAttribute("aria-label", title.textContent);
    const tools = el("div", "sk-toolbar");
    const shape = select([["rect", "Rectangle"], ["arrow", "Arrow"], ["pin", "Pin"]], "Annotation shape");
    const severity = select([["note", "Note"], ["warn", "Warning"], ["blocker", "Blocker"]], "Severity");
    const label = el("input", "sk-label");
    label.placeholder = "Label / 标注";
    label.setAttribute("aria-label", "Annotation label");
    tools.append(shape, severity, label);
    if (Array.isArray(opts.presets) && opts.presets.length) {
      const presets = select([["", "Label presets"]].concat(opts.presets.map((p, i) =>
        [String(i), typeof p === "string" ? p : p.label])), "Label presets");
      presets.onchange = () => {
        if (!presets.value) return;
        const p = opts.presets[Number(presets.value)];
        label.value = typeof p === "string" ? p : p.label;
        if (p.severity) severity.value = p.severity;
        if (p.type) shape.value = p.type;
      };
      tools.append(presets);
    }
    const area = el("div", "sk-frame-area");
    const canvas = el("canvas", "sk-frame");
    const w = canvas.width = frame.width;
    const h = canvas.height = frame.height;
    const ctx = canvas.getContext("2d");
    canvas.setAttribute("aria-label", "Draw annotations on frozen frame");
    area.append(canvas);
    const marks = [];
    let draft = null, pointer = null, start, busy = false, submitted = false;
    const status = el("output", "sk-status");
    status.setAttribute("aria-live", "polite");

    function paint(m) {
      const point = xy => [xy[0] * (w-1), xy[1] * (h-1)];
      const size = Math.max(12, Math.min(40, Math.min(w, h) / 28));
      let x, y, u, v;
      ctx.lineWidth = Math.max(2, size / 6);
      ctx.strokeStyle = ctx.fillStyle = colors[m.severity];
      if (m.type === "rect") {
        [x, y] = point(m.bbox_norm.slice(0, 2));
        [u, v] = point(m.bbox_norm.slice(2));
        ctx.strokeRect(x, y, u-x, v-y);
      } else if (m.type === "arrow") {
        [x, y] = point(m.from_norm);
        [u, v] = point(m.to_norm);
        const angle = Math.atan2(v-y, u-x);
        ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(u, v); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(u, v);
        for (const a of [-.55, .55]) ctx.lineTo(u-size*Math.cos(angle+a), v-size*Math.sin(angle+a));
        ctx.fill();
      } else {
        [x, y] = point(m.point_norm);
      }
      ctx.font = "bold " + size * 1.5 + "px 'Segoe UI Symbol','Microsoft YaHei',sans-serif";
      ctx.textBaseline = "middle";
      const bx = Math.max(0, Math.min(w-size*1.6, x-size*.75));
      const by = Math.max(size*.8, Math.min(h-size*.8, y));
      ctx.strokeStyle = "#111b25";
      ctx.strokeText(badge(m.index), bx, by);
      ctx.fillText(badge(m.index), bx, by);
      if (m.label) {
        ctx.font = size + "px 'Microsoft YaHei',sans-serif";
        const width = Math.min(w, ctx.measureText(m.label).width + 10);
        const px = Math.max(0, Math.min(w-width, bx+size*1.65));
        const py = Math.min(h-size*1.6, Math.max(0, by-size*.8));
        ctx.fillStyle = "#111b25";
        ctx.fillRect(px, py, width, size*1.6);
        ctx.fillStyle = "#fff";
        ctx.fillText(m.label, px+5, py+size*.8, Math.max(1, width-10));
      }
    }

    function redraw() {
      ctx.clearRect(0, 0, w, h);
      ctx.drawImage(frame, 0, 0);
      marks.forEach(paint);
      if (draft) paint(draft);
      undo.disabled = clear.disabled = busy || submitted || !marks.length;
      submit.disabled = busy || submitted || !marks.length;
    }
    function position(e) {
      const box = canvas.getBoundingClientRect();
      const clamp = t => Math.max(0, Math.min(1, t));
      return [clamp((e.clientX-box.left)/box.width), clamp((e.clientY-box.top)/box.height)];
    }
    function extend(p) {
      if (draft.type === "pin") draft.point_norm = p;
      if (draft.type === "arrow") { draft.from_norm = start; draft.to_norm = p; }
      if (draft.type === "rect") draft.bbox_norm = [
        Math.min(start[0],p[0]), Math.min(start[1],p[1]), Math.max(start[0],p[0]), Math.max(start[1],p[1])
      ];
    }
    canvas.onpointerdown = e => {
      if (e.button !== 0 || pointer !== null || busy || submitted) return;
      start = position(e);
      draft = {index: marks.length+1, type: shape.value, severity: severity.value, label: label.value};
      pointer = e.pointerId;
      canvas.setPointerCapture(pointer);
      extend(start);
      redraw();
    };
    canvas.onpointermove = e => {
      if (pointer === e.pointerId) { extend(position(e)); redraw(); }
    };
    canvas.onpointerup = e => {
      if (pointer !== e.pointerId) return;
      extend(position(e));
      marks.push(draft);
      pointer = draft = null;
      canvas.releasePointerCapture(e.pointerId);
      redraw();
    };
    canvas.onlostpointercapture = () => { pointer = draft = null; redraw(); };
    const undo = button("Undo", () => { marks.pop(); redraw(); });
    const clear = button("Clear", () => { marks.length = 0; redraw(); });
    const abort = new AbortController();
    const submit = button("Submit annotations", async () => {
      busy = true;
      redraw();
      status.textContent = "Submitting…";
      try {
        const response = await fetch(opts.apiEndpoint, {
          method: "POST", headers: {"Content-Type": "application/json"}, signal: abort.signal,
          body: JSON.stringify({asset_id: opts.assetId, asset_version: opts.assetVersion, media_kind: opts.mediaKind || "2d",
            camera_pose: pose, annotations: marks, image_b64: imageData})
        });
        if (!response.ok) throw new Error("HTTP " + response.status);
        const packet = await response.json();
        if (!packet.annotated_data_url || !packet.repair_payload) throw new Error("Incomplete annotation packet");
        const burned = el("img", "sk-frame");
        burned.alt = "Burned annotations";
        burned.src = packet.annotated_data_url;
        area.replaceChildren(burned);
        const details = el("details", "sk-directive");
        details.append(el("summary", "", "Repair directive"), el("pre", "", JSON.stringify(packet.repair_payload, null, 2)));
        area.after(details);
        submitted = true;
        status.textContent = "Annotations saved";
        if (opts.onSubmitted) await opts.onSubmitted(packet);
      } catch (err) {
        if (err.name !== "AbortError") status.textContent = err.message;
      } finally {
        busy = false;
        redraw();
      }
    });
    submit.className = "sk-primary";
    const footer = el("footer", "sk-toolbar");
    footer.append(undo, clear, status, submit);
    panel.append(header, tools, area, footer);
    modal.append(panel);
    document.body.append(modal);
    modal.addEventListener("close", () => {
      abort.abort();
      modal.remove();
      if (previousFocus && previousFocus.isConnected) previousFocus.focus();
    }, {once: true});
    modal.showModal();
    redraw();
    return {close, canvas};
  }
  window.SparkFreezeAnnotator = {open};
})();
