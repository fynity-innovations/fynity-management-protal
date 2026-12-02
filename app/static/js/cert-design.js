// Certificate design editor: drag the student name / certificate ID onto the uploaded design.
// Positions are fractions of the page (x from the left, y = text baseline from the top), the same numbers the
// server uses to draw the PDF (services/certificates.py), so what you see here is what students get.
(function () {
  "use strict";
  const form = document.getElementById("cd-form");
  if (!form) return;
  const stage = document.getElementById("cd-stage");
  const img = document.getElementById("cd-img");
  const pageW = parseFloat(form.dataset.pageW);
  const els = { name: document.getElementById("cd-name"), code: document.getElementById("cd-code") };
  const sample = document.getElementById("cd-sample");
  const sampleLink = document.getElementById("cd-sample-pdf");
  let active = "name";

  const field = (n) => form.elements.namedItem(n);
  const val = (key, k) => field(key + "_" + k);

  // a zero-size marker after the text tells us where the baseline is
  Object.values(els).forEach((el) => {
    const mark = document.createElement("i");
    mark.className = "cd-bl";
    mark.style.cssText = "display:inline-block;width:0;height:0;vertical-align:baseline";
    el.appendChild(mark);
  });

  function setText(el, txt) {
    el.firstChild.nodeValue = txt;
  }

  function apply(key) {
    const el = els[key];
    const W = stage.clientWidth, H = stage.clientHeight;
    if (!W || !H) return;
    const scale = W / pageW;
    if (key === "code") {
      const show = document.getElementById("show_code").checked;
      el.style.display = show ? "" : "none";
      if (!show) return;
      setText(el, (field("code_prefix").value || "") + el.dataset.code);
    } else {
      setText(el, (sample && sample.value.trim()) || "Student Name");
    }
    el.style.fontFamily = '"cert-' + val(key, "font").value + '", serif';
    el.style.fontWeight = val(key, "bold").checked ? "700" : "400";
    el.style.fontStyle = val(key, "italic").checked ? "italic" : "normal";
    el.style.textTransform = val(key, "upper").checked ? "uppercase" : "none";
    el.style.color = val(key, "color").value;
    let size = (parseFloat(val(key, "size").value) || 12) * scale;
    el.style.fontSize = size + "px";
    const maxW = (parseFloat(val(key, "max_w").value) || 0.8) * W;
    let width = el.getBoundingClientRect().width;
    if (width > maxW) {                       // same shrink-to-fit rule as the PDF
      size = size * maxW / width;
      el.style.fontSize = size + "px";
      width = el.getBoundingClientRect().width;
    }
    const mark = el.querySelector(".cd-bl");
    const baseline = mark.getBoundingClientRect().top - el.getBoundingClientRect().top;
    const x = parseFloat(val(key, "x").value) * W;
    const y = parseFloat(val(key, "y").value) * H;
    const align = val(key, "align").value;
    const left = align === "center" ? x - width / 2 : align === "right" ? x - width : x;
    el.style.left = left + "px";
    el.style.top = (y - baseline) + "px";
  }

  function applyAll() { apply("name"); apply("code"); }

  function select(key) {
    active = key;
    Object.entries(els).forEach(([k, el]) => el.classList.toggle("is-active", k === key));
    form.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("is-on", b.dataset.tab === key));
    form.querySelectorAll("[data-panel]").forEach((p) => p.classList.toggle("cd-hidden", p.dataset.panel !== key));
  }

  function move(key, dxPx, dyPx) {
    const W = stage.clientWidth, H = stage.clientHeight;
    const clamp = (v) => Math.max(0, Math.min(1, v));
    val(key, "x").value = clamp(parseFloat(val(key, "x").value) + dxPx / W).toFixed(4);
    val(key, "y").value = clamp(parseFloat(val(key, "y").value) + dyPx / H).toFixed(4);
    apply(key);
  }

  // dragging
  Object.entries(els).forEach(([key, el]) => {
    el.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      select(key);
      el.setPointerCapture(e.pointerId);
      let lastX = e.clientX, lastY = e.clientY;
      const onMove = (ev) => { move(key, ev.clientX - lastX, ev.clientY - lastY); lastX = ev.clientX; lastY = ev.clientY; };
      const onUp = () => { el.removeEventListener("pointermove", onMove); el.removeEventListener("pointerup", onUp); };
      el.addEventListener("pointermove", onMove);
      el.addEventListener("pointerup", onUp);
    });
    el.addEventListener("focus", () => select(key));
    el.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 10 : 1;
      const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
      if (d) { e.preventDefault(); move(key, d[0], d[1]); }
    });
  });

  form.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => select(b.dataset.tab)));
  form.querySelectorAll("[data-maxw]").forEach((inp) => inp.addEventListener("input", () => {
    val(inp.dataset.maxw, "max_w").value = (Math.max(5, Math.min(100, parseFloat(inp.value) || 80)) / 100).toFixed(2);
  }));
  form.querySelectorAll("[data-cd]").forEach((inp) => {
    ["input", "change"].forEach((ev) => inp.addEventListener(ev, () => apply(inp.dataset.cd)));
  });
  if (sample) {
    sample.addEventListener("input", () => {
      apply("name");
      const u = new URL(sampleLink.dataset.base, window.location.origin);
      u.searchParams.set("name", sample.value.trim() || "Student Name");
      u.searchParams.set("code", sampleLink.dataset.code);
      sampleLink.href = u.pathname + u.search;
    });
  }

  select("name");
  if (img.complete) applyAll(); else img.addEventListener("load", applyAll);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(applyAll);
  // fonts load lazily: make sure every family used is fetched, then redraw
  if (document.fonts && document.fonts.load) {
    ["name", "code"].forEach((k) => document.fonts.load('40px "cert-' + val(k, "font").value + '"').then(applyAll));
    form.querySelectorAll('select[name$="_font"]').forEach((s) => s.addEventListener("change",
      () => document.fonts.load('40px "cert-' + s.value + '"').then(applyAll)));
  }
  window.addEventListener("resize", applyAll);
})();
