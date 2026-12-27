import { createRenderer, garageView } from "./model-renderer.js";

const presets = {
  reset: garageView,
  front: { yaw: 0, pitch: 0 },
  side: { yaw: Math.PI / 2, pitch: 0 },
  rear: { yaw: Math.PI, pitch: 0 },
  top: { yaw: 0, pitch: Math.PI / 2 },
};
const clamp = (x, min, max) => Math.max(min, Math.min(max, x));

function controls(canvas, dialog, renderer, signal) {
  const view = { wire: false, unlit: false, colour: 0 };
  let frame = 0;
  const pointers = new Map();
  const toggles = {
    wire: dialog.querySelector("[data-camera=wire]"),
    unlit: dialog.querySelector("[data-camera=unlit]"),
  };
  for (const button of Object.values(toggles)) button.setAttribute("aria-pressed", "false");
  function redraw() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const scale = window.devicePixelRatio || 1;
      const width = Math.max(1, Math.round(canvas.clientWidth * scale));
      const height = Math.max(1, Math.round(canvas.clientHeight * scale));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
      renderer.render(view);
    });
  }
  function orbit(yaw, pitch) {
    view.yaw += yaw;
    view.pitch = clamp(view.pitch + pitch, -Math.PI / 2, Math.PI / 2);
    redraw();
  }
  function zoom(factor) {
    view.zoom = clamp(view.zoom * factor, 0.5, 8);
    redraw();
  }
  const colours = dialog.querySelector(".model-colours");
  const panel = colours.querySelector(".model-swatches");
  const { swatches } = renderer;
  colours.hidden = !swatches.length;
  panel.replaceChildren();
  panel.scrollTop = 0;
  const finish = i => swatches[i].metallic ? "Metallic" : "Solid";
  function selectColour(i) {
    view.colour = i;
    const input = panel.children[i];
    input.checked = true;
    // Keep keyboard selection visible within a large palette, without
    // scrolling the dialog or moving focus off the canvas.
    const margin = parseFloat(getComputedStyle(input).scrollMarginTop);
    const top = input.offsetTop - margin;
    if (top < panel.scrollTop) panel.scrollTop = top;
    const bottom = input.offsetTop + input.offsetHeight + margin;
    if (bottom > panel.scrollTop + panel.clientHeight) panel.scrollTop = bottom - panel.clientHeight;
    colours.querySelector(".model-colour").textContent = `${i + 1} / ${swatches.length} · ${finish(i)}`;
    redraw();
  }
  swatches.forEach(({ rgb, stripe, metallic }, i) => {
    const input = document.createElement("input");
    input.type = "radio";
    input.name = "model-paint";
    input.value = String(i);
    input.title = `Colour ${i + 1} · ${finish(i)}`;
    if (stripe) {
      const hex = stripe.map(c => c.toString(16).padStart(2, "0")).join("");
      input.title += " \u00b7 Stripe #" + hex.toUpperCase();
      input.style.setProperty("--stripe", "#" + hex);
    }
    input.setAttribute("aria-label", input.title);
    input.classList.toggle("metallic", metallic);
    input.style.backgroundColor = `rgb(${rgb.join(",")})`;
    input.addEventListener("change", () => selectColour(i), { signal });
    panel.append(input);
  });
  if (swatches.length) selectColour(0);
  function cycle(delta) {
    const count = swatches.length;
    if (count > 1) selectColour((view.colour + count + delta) % count);
  }
  function action(name) {
    if (name === "in") return zoom(1.25);
    if (name === "out") return zoom(1 / 1.25);
    if (Object.hasOwn(toggles, name)) {
      view[name] = !view[name];
      toggles[name].setAttribute("aria-pressed", String(view[name]));
    } else {
      Object.assign(view, { lengths: undefined }, presets[name]);
      view.zoom = 1;
      view.pan = [0, 0];
    }
    redraw();
  }
  dialog.querySelectorAll("[data-camera]").forEach(button => {
    button.addEventListener("click", () => action(button.dataset.camera), { signal });
  });
  canvas.addEventListener("keydown", event => {
    // Some layouts type brackets using AltGr or Option.
    const bracket = event.key === "[" || event.key === "]";
    if (event.metaKey || ((event.ctrlKey || event.altKey) && !(bracket && event.altKey))) return;
    if (event.key.toLowerCase() === "u") {
      event.preventDefault();
      if (!event.repeat) action("unlit");
      return;
    }
    const step = Math.PI / 12;
    const keys = {
      ArrowLeft: () => orbit(-step, 0), ArrowRight: () => orbit(step, 0),
      ArrowUp: () => orbit(0, step), ArrowDown: () => orbit(0, -step),
      "+": () => action("in"), "=": () => action("in"), "-": () => action("out"),
      Home: () => action("reset"),
      "[": () => cycle(-1), "]": () => cycle(1),
    };
    if (Object.hasOwn(keys, event.key)) {
      event.preventDefault();
      keys[event.key]();
    }
  }, { signal });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    zoom(Math.exp(-event.deltaY * (event.deltaMode ? 0.04 : 0.0015)));
  }, { passive: false, signal });
  canvas.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    canvas.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, e);
  }, { signal });
  canvas.addEventListener("lostpointercapture", e => pointers.delete(e.pointerId), { signal });
  canvas.addEventListener("pointermove", e => {
    const prev = pointers.get(e.pointerId);
    if (!prev || !canvas.clientWidth || !canvas.clientHeight) return;
    pointers.set(e.pointerId, e);
    const dx = (e.clientX - prev.clientX) / canvas.clientWidth;
    const dy = (e.clientY - prev.clientY) / canvas.clientHeight;
    if (pointers.size === 2) {
      const other = [...pointers.values()].find(p => p.pointerId !== e.pointerId);
      const span = p => Math.hypot(other.clientX - p.clientX, other.clientY - p.clientY);
      if (span(prev)) zoom(span(e) / span(prev));
    } else if (e.shiftKey) {
      view.pan[0] += 2 * dx;
      view.pan[1] -= 2 * dy;
      redraw();
    } else {
      orbit(-dx * 2 * Math.PI, dy * Math.PI);
    }
  }, { signal });
  canvas.addEventListener("dblclick", () => action("reset"), { signal });
  const resize = new ResizeObserver(redraw);
  resize.observe(canvas);
  signal.addEventListener("abort", () => {
    resize.disconnect();
    cancelAnimationFrame(frame);
    renderer.dispose();
  }, { once: true });
  action("reset");
}

// Keep the model and all listeners local to this opening. Closing while
// Pyodide is loading must never put a stale car in a subsequent dialog.
export async function openModel(title, load) {
  const dialog = document.getElementById("model-viewer");
  if (dialog.open) return;
  const controller = new AbortController();
  const { signal } = controller;
  const canvas = document.createElement("canvas");
  canvas.tabIndex = 0;
  canvas.setAttribute("aria-describedby", "model-help");
  const stage = dialog.querySelector(".model-stage");
  const status = dialog.querySelector("[role=status]");
  const toolbar = dialog.querySelector(".model-toolbar");
  const stats = dialog.querySelector(".model-stats");
  function message(text) {
    status.textContent = text;
    status.hidden = !text;
    toolbar.hidden = Boolean(text);
    canvas.hidden = Boolean(text);
  }
  function setTitle(text) {
    dialog.querySelector("h2").textContent = text;
    canvas.setAttribute("aria-label", text + " in 3D");
  }
  setTitle(title);
  stats.textContent = "";
  stage.append(canvas);
  message("Loading 3D model…");
  dialog.addEventListener("close", () => {
    controller.abort();
    canvas.remove();
  }, { once: true });
  dialog.showModal();
  try {
    const packet = await load(signal);
    if (signal.aborted || !dialog.open) return;
    const { bytes, title: packageTitle } = packet;
    if (packageTitle) setTitle(packageTitle);
    const renderer = createRenderer(canvas, bytes);
    canvas.addEventListener("webglcontextlost", () => {
      controller.abort();
      message("Graphics context lost. Close the viewer and reopen the model.");
    }, { signal });
    stats.textContent = renderer.triangles.toLocaleString() + " triangles";
    message("");
    controls(canvas, dialog, renderer, signal);
    canvas.focus({ preventScroll: true });
  } catch (error) {
    if (!signal.aborted) message("Could not load this model. " + error.message);
  }
}
