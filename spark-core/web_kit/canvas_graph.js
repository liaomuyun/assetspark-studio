/* Mount with {data, onSelectNode(node, context)}. Coordinates stay in canvas
   units during pan/zoom. Context uses the same keys as resolve_active_context. */
(() => {
  "use strict";
  const clone = value => JSON.parse(JSON.stringify(value));
  const ns = "http://www.w3.org/2000/svg";
  const palette = ["#ff647a", "#ffab67", "#efd46b", "#68d297", "#4ed3dd", "#bb96ef"];
  const sides = {left: [0,.5,-1,0], right: [1,.5,1,0], top: [.5,0,0,-1], bottom: [.5,1,0,1]};
  let graphIndex = 0;
  function color(value, fallback) {
    if (/^[1-6]$/.test(value)) return palette[Number(value)-1];
    return /^#[\da-f]{6}$/i.test(value) ? value : fallback;
  }
  function button(label, fn) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.onclick = fn;
    return b;
  }
  function checked(source) {
    const obj = x => x !== null && typeof x === "object" && !Array.isArray(x);
    if (!obj(source)) throw new Error("Canvas must be an object");
    const data = Object.assign({nodes: [], edges: []}, clone(source));
    if (!Array.isArray(data.nodes) || !Array.isArray(data.edges)) throw new Error("Expected nodes and edges arrays");
    const ids = new Set();
    function identity(row) {
      if (!obj(row) || typeof row.id !== "string" || !row.id || ids.has(row.id)) throw new Error("Invalid or duplicate ID");
      if (row.color !== undefined && !(typeof row.color === "string" && /^(?:[1-6]|#[\da-f]{6})$/i.test(row.color))) {
        throw new Error("Invalid color on " + row.id);
      }
      for (const field of ["label", "background"]) {
        if (row[field] !== undefined && typeof row[field] !== "string") throw new Error("Invalid " + field);
      }
      ids.add(row.id);
    }
    for (const node of data.nodes) {
      identity(node);
      if (!["text","file","group","link"].includes(node.type) ||
          !["x","y","width","height"].every(k => Number.isInteger(node[k])) ||
          node.width <= 0 || node.height <= 0) throw new Error("Invalid node " + node.id);
      const key = {text:"text", link:"url", file:"file"}[node.type];
      if (key && typeof node[key] !== "string") throw new Error("Missing " + key + " on " + node.id);
      if (node.type === "file" && node.subpath !== undefined &&
          !(typeof node.subpath === "string" && node.subpath.startsWith("#"))) throw new Error("Invalid file subpath");
      if (node.type === "group" && node.backgroundStyle !== undefined &&
          !["cover", "ratio", "repeat"].includes(node.backgroundStyle)) throw new Error("Invalid group background style");
      if (node.spark !== undefined && !obj(node.spark)) throw new Error("Invalid spark metadata");
    }
    const nodes = new Set(ids);
    for (const edge of data.edges) {
      identity(edge);
      if (!nodes.has(edge.fromNode) || !nodes.has(edge.toNode)) throw new Error("Dangling edge " + edge.id);
      for (const side of [edge.fromSide, edge.toSide]) {
        if (side !== undefined && !Object.prototype.hasOwnProperty.call(sides, side)) throw new Error("Invalid edge side");
      }
      for (const end of [edge.fromEnd, edge.toEnd]) {
        if (end !== undefined && end !== "arrow" && end !== "none") throw new Error("Invalid edge end");
      }
    }
    if (data.sparkMeta !== undefined && !obj(data.sparkMeta)) throw new Error("Invalid sparkMeta");
    if (data.sparkMeta) {
      const meta = data.sparkMeta;
      for (const field of ["updatedAt", "workspace"]) {
        if (meta[field] !== undefined && typeof meta[field] !== "string") throw new Error("Invalid sparkMeta." + field);
      }
      if (meta.version !== undefined && typeof meta.version !== "string" && !Number.isInteger(meta.version)) {
        throw new Error("Invalid sparkMeta.version");
      }
    }
    if (data.sparkMeta && data.sparkMeta.activeContextId != null && !nodes.has(data.sparkMeta.activeContextId)) {
      throw new Error("Unknown active context");
    }
    return data;
  }

  function mount(containerEl, opts = {}) {
    const root = document.createElement("section");
    root.className = "spark-kit sk-graph";
    const toolbar = document.createElement("div");
    toolbar.className = "sk-toolbar";
    const viewport = document.createElement("div");
    viewport.className = "sk-viewport";
    viewport.setAttribute("aria-label", "Canvas blueprint");
    const world = document.createElement("div");
    world.className = "sk-world";
    const wires = document.createElementNS(ns, "svg");
    wires.setAttribute("class", "sk-wires");
    wires.setAttribute("aria-hidden", "true");
    const defs = document.createElementNS(ns, "defs");
    const marker = document.createElementNS(ns, "marker");
    const markerId = "sk-arrow-" + (++graphIndex);
    Object.entries({id:markerId, markerWidth:8, markerHeight:8, refX:7, refY:4,
      orient:"auto-start-reverse", viewBox:"0 0 8 8"}).forEach(([k,v]) => marker.setAttribute(k,v));
    const arrow = document.createElementNS(ns, "path");
    arrow.setAttribute("d","M0 0 L8 4 L0 8 Z");
    arrow.setAttribute("fill","context-stroke");
    marker.append(arrow); defs.append(marker);
    const lines = document.createElementNS(ns, "g");
    wires.append(defs, lines);
    world.append(wires);
    viewport.append(world);
    const status = document.createElement("output");
    status.className = "sk-status";
    status.setAttribute("aria-live", "polite");
    const file = document.createElement("input");
    file.type = "file";
    file.accept = ".canvas,application/json";
    file.hidden = true;
    let data, scale = 1, panX = 0, panY = 0, gesture = null;
    const cards = new Map(), nodes = new Map(), paths = [];
    const limited = value => Math.max(.005, Math.min(4, value));
    function applyView() {
      world.style.transform = "translate(" + panX + "px," + panY + "px) scale(" + scale + ")";
      viewport.style.backgroundSize = (24 * Math.max(.4, scale)) + "px " + (24 * Math.max(.4, scale)) + "px";
      viewport.style.backgroundPosition = panX + "px " + panY + "px";
    }
    function fit() {
      if (!data.nodes.length) { panX = panY = 0; scale = 1; applyView(); return; }
      let l = Infinity, t = Infinity, r = -Infinity, b = -Infinity;
      for (const n of data.nodes) {
        l = Math.min(l,n.x); t = Math.min(t,n.y); r = Math.max(r,n.x+n.width); b = Math.max(b,n.y+n.height);
      }
      const width = viewport.clientWidth, height = viewport.clientHeight;
      scale = limited(Math.min(1.5, Math.max(1,width-48)/(r-l), Math.max(1,height-48)/(b-t)));
      panX = (width-(r+l)*scale)/2;
      panY = (height-(b+t)*scale)/2;
      applyView();
    }
    function touch() {
      if (!data.sparkMeta) data.sparkMeta = {};
      data.sparkMeta.updatedAt = new Date().toISOString();
    }
    function select(id) {
      touch();
      data.sparkMeta.activeContextId = id;
      const node = nodes.get(id);
      for (const [key, card] of cards) card.setAttribute("aria-pressed", String(key === id));
      status.textContent = "Active context · " + id;
      const neighbors = (from, to) => [...new Set(data.edges.filter(e => e[from] === id).map(e => e[to]))];
      const context = {node, spark: node.spark || {}, incoming: neighbors("toNode","fromNode"),
        outgoing: neighbors("fromNode","toNode")};
      if (opts.onSelectNode) opts.onSelectNode(clone(node), clone(context));
    }
    function endpoint(node, side, reach) {
      const [a,b,dx,dy] = sides[side];
      const x = node.x+a*node.width, y = node.y+b*node.height;
      return [x,y,x+dx*reach,y+dy*reach];
    }
    function positionEdge(item) {
      const {edge, path, label} = item;
      const a = nodes.get(edge.fromNode), b = nodes.get(edge.toNode);
      const reach = Math.max(40, Math.min(180, Math.hypot(a.x-b.x,a.y-b.y)/3));
      const [x,y,cx,cy] = endpoint(a,edge.fromSide || (a.x <= b.x ? "right" : "left"),reach);
      const [u,v,cu,cv] = endpoint(b,edge.toSide || (a.x <= b.x ? "left" : "right"),reach);
      path.setAttribute("d","M"+[x,y]+" C"+[cx,cy]+" "+[cu,cv]+" "+[u,v]);
      if (label) {
        label.setAttribute("x",(x+3*cx+3*cu+u)/8);
        label.setAttribute("y",(y+3*cy+3*cv+v)/8-6);
      }
    }
    function place(n) {
      cards.get(n.id).style.transform = "translate(" + n.x + "px," + n.y + "px)";
    }
    function setCanvasData(input) {
      const next = checked(input);
      gesture = null;
      data = next;
      for (const card of cards.values()) card.remove();
      cards.clear(); nodes.clear(); paths.length = 0; lines.replaceChildren();
      const active = data.sparkMeta && data.sparkMeta.activeContextId;
      for (const n of data.nodes) {
        const card = button(n.text || n.file || n.url || n.label || n.id, () => {});
        card.onclick = e => { if (e.detail === 0) select(n.id); }; // Keyboard activation
        card.className = "sk-node sk-node-" + n.type;
        card.dataset.id = n.id;
        card.style.width = n.width+"px";
        card.style.height = n.height+"px";
        card.style.setProperty("--sk-node-color", color(n.color,"var(--sk-cyan)"));
        card.setAttribute("aria-pressed", String(n.id === active));
        nodes.set(n.id,n);
        cards.set(n.id,card);
        world.append(card);
        place(n);
      }
      for (const edge of data.edges) {
        const path = document.createElementNS(ns, "path");
        path.setAttribute("fill","none");
        path.setAttribute("stroke",color(edge.color, "var(--sk-wire)"));
        path.setAttribute("stroke-width","2");
        if (edge.fromEnd === "arrow") path.setAttribute("marker-start","url(#"+markerId+")");
        if (edge.toEnd !== "none") path.setAttribute("marker-end","url(#"+markerId+")");
        lines.append(path);
        const label = edge.label ? document.createElementNS(ns,"text") : null;
        if (label) { label.textContent = edge.label; lines.append(label); }
        const item = {edge,path,label};
        paths.push(item);
        positionEdge(item);
      }
      status.textContent = active ? "Active context · " + active : "";
      fit();
    }
    viewport.onpointerdown = e => {
      if (e.button !== 0 || gesture) return;
      const card = e.target.closest(".sk-node");
      const n = card && nodes.get(card.dataset.id);
      gesture = {id:e.pointerId, startX:e.clientX, startY:e.clientY, x:n ? n.x : panX, y:n ? n.y : panY, n, moved:false};
      viewport.setPointerCapture(e.pointerId);
    };
    viewport.onpointermove = e => {
      if (!gesture || gesture.id !== e.pointerId) return;
      const g = gesture, dx = e.clientX-g.startX, dy = e.clientY-g.startY;
      if (!g.moved && Math.hypot(dx,dy) < 3) return;
      g.moved = true;
      if (g.n) {
        g.n.x = Math.round(g.x+dx/scale);
        g.n.y = Math.round(g.y+dy/scale);
        place(g.n);
        paths.filter(p => p.edge.fromNode === g.n.id || p.edge.toNode === g.n.id).forEach(positionEdge);
        touch();
      } else {
        panX = g.x+dx; panY = g.y+dy; applyView();
      }
    };
    viewport.onpointerup = e => {
      if (!gesture || gesture.id !== e.pointerId) return;
      const g = gesture;
      gesture = null;
      viewport.releasePointerCapture(e.pointerId);
      if (g.n && !g.moved) select(g.n.id);
    };
    viewport.onlostpointercapture = () => { gesture = null; };
    viewport.addEventListener("wheel", e => {
      e.preventDefault();
      if (gesture) return;
      const box = viewport.getBoundingClientRect(), x = e.clientX-box.left, y = e.clientY-box.top;
      const delta = e.deltaY*(e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? viewport.clientHeight : 1);
      const next = limited(scale*Math.exp(-delta*.0015));
      panX = x-(x-panX)*next/scale; panY = y-(y-panY)*next/scale;
      scale = next;
      applyView();
    }, {passive:false});
    function download() {
      const url = URL.createObjectURL(new Blob([JSON.stringify(data,null,2)], {type:"application/json"}));
      const link = document.createElement("a");
      link.href = url;
      link.download = opts.filename || "blueprint.canvas";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    file.onchange = async () => {
      try { if (file.files[0]) setCanvasData(JSON.parse(await file.files[0].text())); }
      catch (err) { status.textContent = err.message; }
      finally { file.value = ""; }
    };
    toolbar.append(button("Fit to view",fit),button("Import .canvas",() => file.click()),
      button("Export .canvas",download), file, status);
    root.append(toolbar,viewport);
    containerEl.replaceChildren(root);
    setCanvasData(opts.data || opts.canvasData || {});
    return {getCanvasData: () => clone(data), setCanvasData, fitToView: fit, destroy() {root.remove();}};
  }
  window.SparkCanvasGraph = {mount};
})();
