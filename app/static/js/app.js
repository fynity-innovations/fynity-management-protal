// Fynity Portal — small progressive enhancements (CSP: script-src 'self', no inline JS).
(function () {
  "use strict";

  // Sidebar toggle on small screens
  const sidebar = document.querySelector(".sidebar");

  // Keep the sidebar where it was when you click a link lower down (each click loads a new page, which would
  // otherwise reset its scroll to the top). Falls back to scrolling the current page's link into view.
  if (sidebar) {
    const KEY = "fynity.sidebarScroll";
    let saved = null;
    try { saved = sessionStorage.getItem(KEY); } catch (e) { /* private mode */ }
    if (saved !== null) sidebar.scrollTop = parseInt(saved, 10) || 0;
    const active = sidebar.querySelector(".nav a.active");
    if (active) {
      const a = active.getBoundingClientRect(), s = sidebar.getBoundingClientRect();
      if (a.top < s.top + 64 || a.bottom > s.bottom) {
        sidebar.scrollTop += a.top - s.top - s.height / 2 + a.height / 2;
      }
    }
    const remember = () => { try { sessionStorage.setItem(KEY, String(sidebar.scrollTop)); } catch (e) { /* ignore */ } };
    sidebar.addEventListener("scroll", remember, { passive: true });
    sidebar.addEventListener("click", remember);
    window.addEventListener("pagehide", remember);
  }
  document.querySelectorAll("[data-toggle-sidebar]").forEach((btn) =>
    btn.addEventListener("click", (e) => { e.stopPropagation(); sidebar && sidebar.classList.toggle("open"); }));

  // User dropdown
  document.querySelectorAll("[data-dropdown]").forEach((btn) => {
    const menu = document.getElementById(btn.getAttribute("data-dropdown"));
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = menu.classList.toggle("open");
      btn.setAttribute("aria-expanded", String(open));
    });
  });

  document.addEventListener("click", (e) => {
    document.querySelectorAll(".dropdown.open").forEach((m) => { if (!m.contains(e.target)) m.classList.remove("open"); });
    if (sidebar && sidebar.classList.contains("open") && !sidebar.contains(e.target)) sidebar.classList.remove("open");
    document.querySelectorAll("details.inline-form[open]").forEach((d) => { if (!d.contains(e.target)) d.removeAttribute("open"); });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    document.querySelectorAll(".dropdown.open").forEach((m) => m.classList.remove("open"));
    document.querySelectorAll("details.inline-form[open]").forEach((d) => d.removeAttribute("open"));
    sidebar && sidebar.classList.remove("open");
  });

  // Confirmation for destructive buttons: <button data-confirm="Are you sure?">
  document.addEventListener("submit", (e) => {
    const btn = e.submitter;
    const msg = btn && btn.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // Dependent dropdown: <select data-filter-by="client_id"> keeps only options whose data-client matches
  document.querySelectorAll("select[data-filter-by]").forEach((dep) => {
    const parent = document.getElementById(dep.getAttribute("data-filter-by"));
    if (!parent) return;
    const attr = "data-" + (dep.getAttribute("data-filter-attr") || "client");
    const sync = () => {
      Array.from(dep.options).forEach((o) => {
        const owner = o.getAttribute(attr);
        o.hidden = Boolean(owner) && owner !== parent.value;
        if (o.hidden && o.selected) dep.value = "";
      });
    };
    parent.addEventListener("change", sync);
    sync();
  });

  // Photo cropper: <input type=file data-crop [data-crop-submit]> — drag to move, zoom (slider / wheel / pinch),
  // rotate, round preview. The cropped square (600×600 JPEG) replaces the chosen file before upload.
  (function () {
    const inputs = document.querySelectorAll("input[type=file][data-crop]");
    if (!inputs.length) return;
    const OUT = 600, VIEW = 300;

    function openCropper(input, file) {
      const url = URL.createObjectURL(file);
      const img = new Image();
      const wrap = document.createElement("div");
      wrap.className = "crop-modal";
      wrap.setAttribute("role", "dialog");
      wrap.setAttribute("aria-modal", "true");
      wrap.setAttribute("aria-label", "Adjust photo");
      wrap.innerHTML =
        '<div class="crop-card">' +
        '  <div class="crop-head"><h2>Adjust your photo</h2><button type="button" class="icon-btn" data-c="cancel" aria-label="Close">✕</button></div>' +
        '  <div class="crop-stage"><canvas width="' + VIEW + '" height="' + VIEW + '"></canvas><div class="crop-ring" aria-hidden="true"></div></div>' +
        '  <p class="crop-tip">Drag to move · scroll or use the slider to zoom</p>' +
        '  <div class="crop-tools">' +
        '    <button type="button" class="icon-btn" data-c="out" aria-label="Zoom out">−</button>' +
        '    <input type="range" min="1" max="4" step="0.01" value="1" aria-label="Zoom">' +
        '    <button type="button" class="icon-btn" data-c="in" aria-label="Zoom in">＋</button>' +
        '    <button type="button" class="btn btn-sm" data-c="rotate" title="Rotate 90°">⟳ Rotate</button>' +
        '    <button type="button" class="btn btn-sm" data-c="reset">Reset</button>' +
        '  </div>' +
        '  <div class="crop-actions"><button type="button" class="btn" data-c="cancel">Cancel</button>' +
        '    <button type="button" class="btn btn-primary" data-c="ok">Use this photo</button></div>' +
        '</div>';
      document.body.appendChild(wrap);
      document.body.classList.add("crop-open");
      const canvas = wrap.querySelector("canvas"), ctx = canvas.getContext("2d");
      const slider = wrap.querySelector("input[type=range]");
      let zoom = 1, rot = 0, ox = 0, oy = 0, base = 1;

      function dims() {                       // image size after rotation
        const r = rot % 180 !== 0;
        return { w: r ? img.height : img.width, h: r ? img.width : img.height };
      }
      function clamp() {                      // never leave empty space inside the crop square
        const d = dims(), s = base * zoom;
        const maxX = Math.max(0, (d.w * s - VIEW) / 2), maxY = Math.max(0, (d.h * s - VIEW) / 2);
        ox = Math.min(maxX, Math.max(-maxX, ox));
        oy = Math.min(maxY, Math.max(-maxY, oy));
      }
      function draw(c, size) {
        const g = c.getContext("2d"), k = size / VIEW, s = base * zoom * k;
        g.save();
        g.fillStyle = "#fff"; g.fillRect(0, 0, size, size);
        g.translate(size / 2 + ox * k, size / 2 + oy * k);
        g.rotate(rot * Math.PI / 180);
        g.drawImage(img, -img.width * s / 2, -img.height * s / 2, img.width * s, img.height * s);
        g.restore();
      }
      function render() { clamp(); draw(canvas, VIEW); }
      function setZoom(z) { zoom = Math.min(4, Math.max(1, z)); slider.value = zoom; render(); }
      function reset() { const d = dims(); base = VIEW / Math.min(d.w, d.h); zoom = 1; ox = oy = 0; slider.value = 1; render(); }
      function close() {
        wrap.remove(); document.body.classList.remove("crop-open"); URL.revokeObjectURL(url);
        document.removeEventListener("keydown", onKey);
      }
      function onKey(e) { if (e.key === "Escape") { input.value = ""; close(); } }

      img.onload = reset;
      img.onerror = () => { close(); alert("This image can't be opened. Try a JPG or PNG."); input.value = ""; };
      img.src = url;

      // drag / pinch
      const pts = new Map();
      let last = null, pinch = null;
      canvas.addEventListener("pointerdown", (e) => { canvas.setPointerCapture(e.pointerId); pts.set(e.pointerId, e); last = { x: e.clientX, y: e.clientY }; });
      canvas.addEventListener("pointermove", (e) => {
        if (!pts.has(e.pointerId)) return;
        pts.set(e.pointerId, e);
        if (pts.size === 2) {
          const [a, b] = [...pts.values()], dist = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
          if (pinch) setZoom(zoom * dist / pinch);
          pinch = dist; return;
        }
        if (last) { ox += e.clientX - last.x; oy += e.clientY - last.y; last = { x: e.clientX, y: e.clientY }; render(); }
      });
      const up = (e) => { pts.delete(e.pointerId); if (pts.size < 2) pinch = null; if (!pts.size) last = null; };
      canvas.addEventListener("pointerup", up); canvas.addEventListener("pointercancel", up);
      canvas.addEventListener("wheel", (e) => { e.preventDefault(); setZoom(zoom * (e.deltaY < 0 ? 1.08 : 0.93)); }, { passive: false });
      slider.addEventListener("input", () => setZoom(parseFloat(slider.value)));
      document.addEventListener("keydown", onKey);

      wrap.addEventListener("click", (e) => {
        const c = e.target.closest("[data-c]");
        if (e.target === wrap) { input.value = ""; close(); return; }
        if (!c) return;
        const a = c.getAttribute("data-c");
        if (a === "in") setZoom(zoom + 0.2);
        else if (a === "out") setZoom(zoom - 0.2);
        else if (a === "rotate") { rot = (rot + 90) % 360; reset(); }
        else if (a === "reset") { rot = 0; reset(); }
        else if (a === "cancel") { input.value = ""; close(); }
        else if (a === "ok") {
          const outC = document.createElement("canvas"); outC.width = OUT; outC.height = OUT;
          draw(outC, OUT);
          outC.toBlob((blob) => {
            if (!blob) { close(); return; }
            const name = (file.name.replace(/\.[^.]+$/, "") || "photo") + ".jpg";
            const dt = new DataTransfer();
            dt.items.add(new File([blob], name, { type: "image/jpeg" }));
            input.files = dt.files;
            input.dataset.cropped = "1";
            input.dispatchEvent(new Event("change", { bubbles: true }));
            delete input.dataset.cropped;
            close();
            if (input.hasAttribute("data-crop-submit") && input.form) input.form.submit();
          }, "image/jpeg", 0.9);
        }
      });
    }

    inputs.forEach((input) => {
      input.addEventListener("change", (e) => {
        if (input.dataset.cropped) return;            // our own replacement — let previews update
        const file = input.files && input.files[0];
        if (!file || !file.type.startsWith("image/")) return;
        e.stopImmediatePropagation();                // previews wait until the crop is done
        openCropper(input, file);
      }, true);
    });
  })();

  // Photo picker preview: <input type=file data-photo-input> inside .photo-pick with <img data-photo-preview>
  document.querySelectorAll("[data-photo-input]").forEach((input) => {
    const box = input.closest(".photo-pick");
    const img = box && box.querySelector("[data-photo-preview]");
    const empty = box && box.querySelector(".photo-empty");
    input.addEventListener("change", () => {
      const file = input.files && input.files[0];
      if (!img || !file || !file.type.startsWith("image/")) return;
      img.src = URL.createObjectURL(file);
      img.hidden = false;
      if (empty) empty.hidden = true;
    });
  });

  // "Permanent address is same as current address"
  document.querySelectorAll("[data-same-address]").forEach((box) => {
    const form = box.closest("form");
    const current = form && form.querySelector("textarea[name$='current_address']");
    const permanent = form && form.querySelector("[data-permanent]");
    if (!current || !permanent) return;
    const sync = () => {
      permanent.readOnly = box.checked;
      if (box.checked) permanent.value = current.value;
    };
    box.addEventListener("change", sync);
    current.addEventListener("input", () => { if (box.checked) permanent.value = current.value; });
    sync();
  });

  // Mobile number fields: digits only, max 10
  document.querySelectorAll("input[maxlength='10'][inputmode='numeric']").forEach((el) =>
    el.addEventListener("input", () => { el.value = el.value.replace(/\D/g, "").slice(0, 10); }));

  // Auto-submit filter selects marked data-autosubmit
  document.querySelectorAll("select[data-autosubmit], input[data-autosubmit]").forEach((sel) =>
    sel.addEventListener("change", () => sel.form && sel.form.submit()));

  // Check-box groups: <form data-check-group> with [data-check-all] / [data-check-none] / [data-check-weekdays]
  document.querySelectorAll("[data-check-group]").forEach((group) => {
    const boxes = () => Array.from(group.querySelectorAll("input[type=checkbox]:not(:disabled)"));
    const counter = group.querySelector("[data-check-count]");
    const update = () => { if (counter) counter.textContent = boxes().filter((b) => b.checked).length + " selected"; };
    const set = (fn) => { boxes().forEach((b) => { b.checked = fn(b); }); update(); };
    const on = (sel, fn) => { const el = group.querySelector(sel); if (el) el.addEventListener("click", () => set(fn)); };
    on("[data-check-all]", () => true);
    on("[data-check-none]", () => false);
    on("[data-check-weekdays]", (b) => b.dataset.weekday !== "6");
    group.addEventListener("change", update);
    update();
  });

  // "Select all" checkbox: <input type=checkbox data-toggle-all="ids"> ticks every name="ids" box in its form
  document.querySelectorAll("input[data-toggle-all]").forEach((master) => {
    const scope = master.form || document;
    const name = master.getAttribute("data-toggle-all");
    master.addEventListener("change", () => {
      scope.querySelectorAll(`input[type=checkbox][name="${name}"]`).forEach((b) => { b.checked = master.checked; });
    });
  });

  // Print buttons (no inline JS allowed by the CSP)
  document.querySelectorAll("[data-print]").forEach((b) => b.addEventListener("click", () => window.print()));

  // Copy-to-clipboard buttons: <button data-copy="#input-id">
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const src = document.querySelector(btn.getAttribute("data-copy"));
      if (!src) return;
      const text = src.value || src.textContent;
      try { await navigator.clipboard.writeText(text); }
      catch (e) { src.select && src.select(); document.execCommand && document.execCommand("copy"); }
      const old = btn.textContent;
      btn.textContent = "Copied ✓";
      setTimeout(() => { btn.textContent = old; }, 1800);
    });
  });

  // Feedback form builder: add / remove / reorder questions
  document.querySelectorAll("[data-qbuilder]").forEach((b) => {
    const list = b.querySelector("[data-q-list]");
    const tpl = b.querySelector("template[data-q-template]");
    let next = parseInt(b.getAttribute("data-next") || "0", 10);
    const sync = (card) => {
      const kind = card.querySelector("[data-q-kind]").value;
      const opts = card.querySelector("[data-q-options-wrap]");
      if (opts) opts.hidden = !(kind === "choice" || kind === "checkboxes" || kind === "select");
      const ov = card.querySelector("[data-q-overall-wrap]");
      if (ov) ov.hidden = !(kind === "rating" || kind === "scale10");
    };
    const number = () => {
      let n = 0;
      list.querySelectorAll("[data-q]").forEach((c) => {
        if (!c.hidden) { n += 1; const el = c.querySelector("[data-q-num]"); if (el) el.textContent = n; }
      });
    };
    b.addEventListener("change", (e) => {
      if (e.target.matches("[data-q-kind]")) sync(e.target.closest("[data-q]"));
    });
    b.addEventListener("click", (e) => {
      const btn = e.target.closest("button");
      if (!btn) return;
      if (btn.matches("[data-q-add]")) {
        const html = tpl.innerHTML.split("__i__").join("n" + (next++));
        list.insertAdjacentHTML("beforeend", html);
        const card = list.lastElementChild;
        sync(card); number();
        const input = card.querySelector(".q-label");
        if (input) input.focus();
        return;
      }
      const card = btn.closest("[data-q]");
      if (!card) return;
      if (btn.matches("[data-q-remove]")) {
        card.querySelector("[data-q-delete]").value = "1";
        card.hidden = true;
      } else if (btn.getAttribute("data-q-move") === "up") {
        let prev = card.previousElementSibling;
        while (prev && prev.hidden) prev = prev.previousElementSibling;
        if (prev) list.insertBefore(card, prev);
      } else if (btn.getAttribute("data-q-move") === "down") {
        let nxt = card.nextElementSibling;
        while (nxt && nxt.hidden) nxt = nxt.nextElementSibling;
        if (nxt) list.insertBefore(nxt, card);
      }
      number();
    });
    list.querySelectorAll("[data-q]").forEach(sync);
    number();
  });


  // Live mirror: <div data-mirror="#textarea"> … <p data-mirror-text> updates as you type
  document.querySelectorAll("[data-mirror]").forEach((box) => {
    const src = document.querySelector(box.getAttribute("data-mirror"));
    const out = box.querySelector("[data-mirror-text]");
    if (!src || !out) return;
    const sync = () => {
      const v = src.value.trim();
      out.textContent = v || "Your note will appear here.";
      box.classList.toggle("is-empty", !v);
    };
    src.addEventListener("input", sync);
    sync();
  });

  // Drive: drop files anywhere on a folder page to upload them; only one ⋮ / pop-up menu open at a time
  document.querySelectorAll("[data-dropzone]").forEach((zone) => {
    const input = zone.querySelector("[data-upload-input]");
    if (!input) return;
    let depth = 0;
    const on = () => zone.classList.add("is-dragging"), off = () => zone.classList.remove("is-dragging");
    zone.addEventListener("dragenter", (e) => { if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) { depth++; on(); e.preventDefault(); } });
    zone.addEventListener("dragover", (e) => { if (zone.classList.contains("is-dragging")) e.preventDefault(); });
    zone.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) off(); });
    zone.addEventListener("drop", (e) => {
      if (!e.dataTransfer || !e.dataTransfer.files.length) return;
      e.preventDefault(); depth = 0; off();
      input.files = e.dataTransfer.files;
      input.form.submit();
    });
  });
  document.querySelectorAll(".tb-pop, .file-menu").forEach((d) => {
    d.addEventListener("toggle", () => {
      if (!d.open) return;
      document.querySelectorAll(".tb-pop[open], .file-menu[open]").forEach((o) => { if (o !== d) o.open = false; });
    });
  });
  document.addEventListener("click", (e) => {
    document.querySelectorAll(".tb-pop[open], .file-menu[open]").forEach((o) => { if (!o.contains(e.target)) o.open = false; });
  });

  // Live search in a list: <input data-filter-list="#list"> hides rows whose data-name doesn't match
  document.querySelectorAll("input[data-filter-list]").forEach((box) => {
    const list = document.querySelector(box.getAttribute("data-filter-list"));
    if (!list) return;
    box.addEventListener("input", () => {
      const q = box.value.trim().toLowerCase();
      list.querySelectorAll("[data-name]").forEach((row) => { row.hidden = q && !row.dataset.name.includes(q); });
    });
  });

  // Indian mobile fields: fixed "+91" in front, 10 digits typed
  document.querySelectorAll("input[data-phone]").forEach((input) => {
    if (input.parentElement.classList.contains("phone-wrap")) return;
    const wrap = document.createElement("div");
    wrap.className = "phone-wrap";
    input.parentNode.insertBefore(wrap, input);
    const cc = document.createElement("span");
    cc.className = "phone-cc";
    cc.textContent = "+91";
    cc.setAttribute("aria-hidden", "true");
    wrap.appendChild(cc);
    wrap.appendChild(input);
    input.maxLength = 10;
    input.value = input.value.replace(/^\+?91(?=\d{10}$)/, "");
  });

  // Auto-dismiss success flashes
  setTimeout(() => document.querySelectorAll(".flash-success").forEach((f) => f.remove()), 6000);
})();

// Progress / quota bars: <span data-pct="42"> (inline styles are blocked by the CSP, so set widths here)
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-pct]").forEach((el) => {
    const v = Math.max(0, Math.min(100, parseFloat(el.getAttribute("data-pct")) || 0));
    el.style.width = v + "%";
  });
});
