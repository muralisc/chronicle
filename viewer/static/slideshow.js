(function () {
  "use strict";

  const SLIDE_MS = (window.SLIDE_SECONDS || 60) * 1000;
  const KB_MAX_SCALE = 1.30;
  const KB_PAN_PCT = 2;
  // Portrait photo on a landscape screen: when each step ends, as a share of the dwell.
  const PORTRAIT_STEPS = { whole: 0.13, zoomedIn: 0.26, holdTop: 0.32, panned: 0.82, zoomedOut: 0.95 };

  const imgs = [document.getElementById("img-a"), document.getElementById("img-b")];
  const dateEl = document.getElementById("date");
  const yearsEl = document.getElementById("years-ago");
  const counterEl = document.getElementById("counter");
  const pathEl = document.getElementById("path");
  const windowEl = document.getElementById("window-info");
  const nextRefreshEl = document.getElementById("next-refresh");
  const deleteBtn = document.getElementById("delete-btn");
  const privateBtn = document.getElementById("private-btn");
  const newSetBtn = document.getElementById("new-set-btn");
  const captionEl = document.getElementById("caption");
  const captionToggleBtn = document.getElementById("caption-toggle-btn");
  const rotateBtns = {
    90: document.getElementById("rotate-90-btn"),
    180: document.getElementById("rotate-180-btn"),
    270: document.getElementById("rotate-270-btn"),
  };
  const overlay = document.getElementById("overlay");
  const emptyEl = document.getElementById("empty");
  const dwellFill = document.getElementById("dwell-fill");

  let subset = [];
  let meta = {};      // active subset's window summary (window_days/available/viewed)
  let index = 0;      // index of the currently shown photo
  let front = 0;      // which <img> is currently visible
  let current = null; // current photo object
  let timer = null;

  // Caption visibility is independent of the buttons-overlay's hover/tap
  // reveal, and persists across reloads.
  const CAPTION_KEY = "chronicle.captionsVisible";
  function loadCaptionsVisible() {
    const v = localStorage.getItem(CAPTION_KEY);
    return v === null ? true : v === "true";
  }
  function applyCaptionsVisible(visible) {
    captionEl.classList.toggle("hidden", !visible);
    captionToggleBtn.setAttribute("aria-pressed", visible ? "true" : "false");
  }
  applyCaptionsVisible(loadCaptionsVisible());

  async function fetchSubset() {
    const res = await fetch("/api/subset", { cache: "no-store" });
    if (!res.ok) throw new Error("subset fetch failed: " + res.status);
    return res.json();
  }

  // The API returns { photos: [...], window_days, available, viewed }.
  function applySubset(data) {
    subset = data.photos || [];
    meta = data;
    emptyEl.hidden = subset.length !== 0;
  }

  async function loadSubset() {
    try {
      applySubset(await fetchSubset());
    } catch (e) {
      console.error(e);
    }
  }

  function windowText() {
    if (!meta.window_days) return "";
    let s = `±${meta.window_days}d window`;
    if (meta.available > 0) s += ` · ${meta.viewed}/${meta.available} viewed`;
    return s;
  }

  function nextRefreshText() {
    if (!meta.next_refresh_at) return "";
    const ms = new Date(meta.next_refresh_at).getTime() - Date.now();
    if (ms <= 0) return "next set any moment";
    const totalMins = Math.round(ms / 60000);
    const days = Math.floor(totalMins / 1440);
    const hrs = Math.floor((totalMins % 1440) / 60);
    const mins = totalMins % 60;
    const parts = [];
    if (days > 0) parts.push(`${days}d`);
    if (days > 0 || hrs > 0) parts.push(`${hrs}h`);
    parts.push(`${mins}m`);
    return `next set in ${parts.join(" ")}`;
  }

  const ROT_CLASSES = ["rot-0", "rot-90", "rot-180", "rot-270"];
  function applyRotateClass(imgEl, deg) {
    imgEl.classList.remove(...ROT_CLASSES);
    imgEl.classList.add("rot-" + (((deg % 360) + 360) % 360));
  }

  // How much to enlarge a fitted portrait photo so it fills the screen's width.
  // 0 if the photo (as shown, after rotation) or the screen isn't the right shape.
  function portraitFillScale(imgEl, deg) {
    const sideways = deg % 180 !== 0;
    const w = sideways ? imgEl.naturalHeight : imgEl.naturalWidth;
    const h = sideways ? imgEl.naturalWidth : imgEl.naturalHeight;
    if (!w || h <= w || window.innerWidth <= window.innerHeight) return 0;
    return (window.innerWidth / window.innerHeight) * (h / w);
  }

  // Whole photo, zoom to full width at the top, drift down, back to the whole photo.
  function portraitKeyframes(deg, fill) {
    // The shift comes before rotate(), so it is always vertical on the screen.
    const at = (shiftVh, scale) =>
      `translate(-50%, -50%) translateY(${shiftVh}vh) rotate(${deg}deg) scale(${scale})`;
    const edge = 50 * (fill - 1);   // shift that lines the photo's edge up with the screen's
    const whole = at(0, 1), top = at(edge, fill), bottom = at(-edge, fill);
    const t = PORTRAIT_STEPS, easing = "ease-in-out";
    return [
      { transform: whole, offset: 0 },
      { transform: whole, offset: t.whole, easing },
      { transform: top, offset: t.zoomedIn },
      { transform: top, offset: t.holdTop, easing },
      { transform: bottom, offset: t.panned, easing },
      { transform: whole, offset: t.zoomedOut },
      { transform: whole, offset: 1 },
    ];
  }

  // Slow pan/zoom over the full dwell time. Owns the whole `transform`
  // (including rotation) for the duration of the animation, so it must be
  // restarted whenever the photo or its rotation changes. The photo must be
  // loaded: its shape decides the movement.
  function startKenBurns(imgEl, deg) {
    imgEl.getAnimations().forEach((a) => {
      if (!(a instanceof CSSTransition)) a.cancel();   // leave the opacity fade alone
    });
    const fill = portraitFillScale(imgEl, deg);
    if (fill) {
      imgEl.animate(portraitKeyframes(deg, fill), { duration: SLIDE_MS, fill: "forwards" });
      return;
    }
    const base = `translate(-50%, -50%) rotate(${deg}deg)`;
    const zoomIn = Math.random() < 0.5;
    const panX = (Math.random() < 0.5 ? 1 : -1) * KB_PAN_PCT;
    const panY = (Math.random() < 0.5 ? 1 : -1) * KB_PAN_PCT;
    const rest = `${base} scale(1) translate(0%, 0%)`;
    const zoomed = `${base} scale(${KB_MAX_SCALE}) translate(${panX}%, ${panY}%)`;
    imgEl.animate(
      [{ transform: zoomIn ? rest : zoomed }, { transform: zoomIn ? zoomed : rest }],
      { duration: SLIDE_MS, easing: "linear", fill: "forwards" },
    );
  }

  // Restart the fill animation from empty so it always tracks the current dwell.
  function resetDwellBar() {
    dwellFill.style.transition = "none";
    dwellFill.style.width = "0%";
    void dwellFill.offsetWidth; // force reflow so the next transition isn't coalesced
    dwellFill.style.transition = `width ${SLIDE_MS}ms linear`;
    dwellFill.style.width = "100%";
  }

  // --- Auto look ------------------------------------------------------------
  // Measures the photo and picks four numbers. They are stored, previewed here as
  // an SVG filter, and later baked in on M1 with ImageMagick. When changing the
  // measurement or its limits, also change RECIPE: it is saved with the numbers.
  const RECIPE = "auto-1";
  const LUMA = [0.213, 0.715, 0.072];
  const autoBtn = document.getElementById("auto-btn");
  const autoSetBtn = document.getElementById("auto-set-btn");

  function measureAuto(imgEl) {
    const scale = Math.min(1, 256 / Math.max(imgEl.naturalWidth, imgEl.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(imgEl.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(imgEl.naturalHeight * scale));
    const ctx = canvas.getContext("2d");
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(imgEl, 0, 0, canvas.width, canvas.height);
    const d = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    const n = d.length / 4;
    const luma = new Float32Array(n), brightest = new Float32Array(n);
    let chroma = 0;
    for (let i = 0; i < n; i++) {
      const r = d[4 * i] / 255, g = d[4 * i + 1] / 255, b = d[4 * i + 2] / 255;
      luma[i] = LUMA[0] * r + LUMA[1] * g + LUMA[2] * b;
      brightest[i] = Math.max(r, g, b);
      chroma += (brightest[i] - Math.min(r, g, b)) / n;
    }
    luma.sort();
    brightest.sort();
    // Levels: most of the way to full range, ignoring 0.5% of pixels at each end.
    const black = 0.8 * Math.min(luma[Math.floor(0.005 * n)], 0.08);
    const white = 1 - 0.8 * Math.min(1 - brightest[Math.floor(0.995 * n)], 0.15);
    // Midtones: lift the median towards 0.46, never darken, at most +45%.
    const median = Math.min(Math.max((luma[Math.floor(n / 2)] - black) / (white - black), 0.01), 0.99);
    const gamma = median >= 0.46 ? 1
      : Math.min(1.45, 1 + 0.9 * (Math.log(median) / Math.log(0.46) - 1));
    // Colour: up to +25% for muted photos, nothing for colourful ones.
    const saturation = 1 + 0.25 * Math.min(Math.max((0.30 - chroma) / 0.20, 0), 1);
    const round = (x) => Math.round(x * 1000) / 1000;
    return { recipe: RECIPE, black: round(black), white: round(white), gamma: round(gamma), saturation: round(saturation) };
  }

  // Must stay identical to magick_args() in common/auto_look.py.
  function autoFilter(id, a) {
    const range = a.white - a.black, sat = a.saturation;
    const matrix = [0, 1, 2].map((row) =>
      LUMA.map((l, col) => l * (1 - sat) + (row === col ? sat : 0)).join(" ") + " 0 0",
    ).join(" ") + " 0 0 0 1 0";
    const perChannel = (attrs) =>
      "<feComponentTransfer>" + ["R", "G", "B"].map((ch) => `<feFunc${ch} ${attrs}/>`).join("") + "</feComponentTransfer>";
    return `<svg width="0" height="0"><filter id="${id}" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">` +
      perChannel(`type="linear" slope="${1 / range}" intercept="${-a.black / range}"`) +
      perChannel(`type="gamma" amplitude="1" exponent="${1 / a.gamma}" offset="0"`) +
      `<feColorMatrix type="matrix" values="${matrix}"/></filter></svg>`;
  }

  const filterHost = document.createElement("div");
  filterHost.style.cssText = "position:absolute;width:0;height:0;overflow:hidden";
  document.body.appendChild(filterHost);

  // Preview Auto on an <img>, unless the file already has it baked in. A baked
  // look that was turned off stays visible until the next sync.
  let filterSeq = 0;
  function applyAuto(imgEl, photo) {
    if (imgEl.filterEl) imgEl.filterEl.remove();
    imgEl.filterEl = null;
    imgEl.style.filter = "";
    if (!photo.auto || photo.auto_baked) return;
    const id = `auto-${++filterSeq}`;
    const el = document.createElement("div");
    el.innerHTML = autoFilter(id, photo.auto);
    filterHost.appendChild(el);
    imgEl.filterEl = el;
    imgEl.style.filter = `url(#${id})`;
  }

  function updateAutoBtns() {
    if (!autoBtn || !current) return;   // no buttons: page from before an upgrade
    autoBtn.textContent = current.auto ? "Auto: on" : current.auto_baked ? "Auto: off at sync" : "Auto";
    autoBtn.setAttribute("aria-pressed", current.auto ? "true" : "false");
    const all = subset.every((p) => p.auto);
    autoSetBtn.textContent = all ? "Auto set: on" : "Auto set";
    autoSetBtn.setAttribute("aria-pressed", all ? "true" : "false");
  }

  function setOverlay(photo) {
    counterEl.textContent = `${index + 1} / ${subset.length}`;
    dateEl.textContent = photo.date;
    yearsEl.textContent =
      photo.years_ago > 0 ? `(${photo.years_ago} yr${photo.years_ago > 1 ? "s" : ""} ago)` : "";
    pathEl.textContent = photo.rel_path;
    pathEl.classList.remove("copied");
    windowEl.textContent = windowText();
    nextRefreshEl.textContent = nextRefreshText();
    deleteBtn.setAttribute("aria-pressed", photo.marked ? "true" : "false");
    privateBtn.setAttribute("aria-pressed", photo.private ? "true" : "false");
    updateAutoBtns();
  }

  function show(i) {
    if (subset.length === 0) return;
    index = (i % subset.length + subset.length) % subset.length; // wrap both ways
    const photo = subset[index];
    current = photo;
    const back = 1 - front;
    const backImg = imgs[back];
    backImg.onload = () => {
      startKenBurns(backImg, photo.rotate_deg || 0);
      backImg.classList.add("visible");
      imgs[front].classList.remove("visible");
      front = back;
    };
    backImg.src = photo.url;
    applyRotateClass(backImg, photo.rotate_deg || 0);
    applyAuto(backImg, photo);
    setOverlay(photo);
    resetDwellBar();
  }

  async function next() {
    // Past the end: refetch so x-hour reselection is picked up, then restart.
    if (index + 1 >= subset.length) {
      await loadSubset();
      if (subset.length === 0) return;
      show(0);
    } else {
      show(index + 1);
    }
  }

  function prev() {
    show(index - 1); // wraps to the last photo at the start
  }

  function startTimer() {
    clearInterval(timer);
    timer = setInterval(next, SLIDE_MS);
  }

  // Manual navigation also resets the dwell timer so the photo doesn't jump away.
  function goNext() {
    next();
    startTimer();
  }
  function goPrev() {
    prev();
    startTimer();
  }

  async function start() {
    await loadSubset();
    if (subset.length === 0) {
      emptyEl.hidden = false;
      return;
    }
    show(0);
    startTimer();
  }

  async function queueRotate(deg) {
    if (!current) return;
    const res = await fetch(`/api/rotate/${current.id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ deg }),
    });
    if (!res.ok) return;
    const data = await res.json();
    current.rotate_deg = data.rotate_deg;
    const inSubset = subset.find((p) => p.id === current.id);
    if (inSubset) inSubset.rotate_deg = data.rotate_deg;
    applyRotateClass(imgs[front], data.rotate_deg);
    startKenBurns(imgs[front], data.rotate_deg);
  }
  rotateBtns[90].addEventListener("click", (ev) => { ev.stopPropagation(); queueRotate(90); });
  rotateBtns[180].addEventListener("click", (ev) => { ev.stopPropagation(); queueRotate(180); });
  rotateBtns[270].addEventListener("click", (ev) => { ev.stopPropagation(); queueRotate(270); });

  deleteBtn.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    if (!current) return;
    const res = await fetch(`/api/mark/${current.id}`, { method: "POST" });
    if (!res.ok) return;
    const data = await res.json();
    current.marked = data.marked;
    // keep the subset copy in sync too
    const inSubset = subset.find((p) => p.id === current.id);
    if (inSubset) inSubset.marked = data.marked;
    deleteBtn.setAttribute("aria-pressed", data.marked ? "true" : "false");
  });

  privateBtn.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    if (!current) return;
    const res = await fetch(`/api/private/${current.id}`, { method: "POST" });
    if (!res.ok) return;
    const data = await res.json();
    current.private = data.private;
    // keep the subset copy in sync too
    const inSubset = subset.find((p) => p.id === current.id);
    if (inSubset) inSubset.private = data.private;
    privateBtn.setAttribute("aria-pressed", data.private ? "true" : "false");
  });

  async function setAuto(photo, on) {
    let look = null;
    if (on) {
      if (photo.auto_baked) {
        look = photo.auto_baked;   // the file already has it; measuring it again would be wrong
      } else {
        const img = new Image();
        img.src = photo.url;
        await img.decode();
        look = measureAuto(img);
      }
    }
    const res = await fetch(`/api/auto/${photo.id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto: look }),
    });
    if (!res.ok) throw new Error("auto failed: " + res.status);
    const data = await res.json();
    photo.auto = data.auto;
    photo.auto_baked = data.auto_baked;
    if (photo === current) applyAuto(imgs.find((el) => el.src.endsWith(photo.url)) || imgs[front], photo);
  }

  let autoBusy = false;
  async function runAuto(btn, photos, on) {
    if (autoBusy) return;
    autoBusy = true;
    btn.textContent = "Working…";
    let failed = 0;
    for (const photo of photos) {
      try {
        await setAuto(photo, on);
      } catch (e) {
        console.error(e);
        failed++;
      }
    }
    autoBusy = false;
    updateAutoBtns();
    if (failed) btn.textContent = `${failed} failed`;
  }

  if (autoBtn && autoSetBtn) {
    autoBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (current) runAuto(autoBtn, [current], !current.auto);
    });
    // Turns Auto on for the photos that lack it; once all have it, off for all.
    autoSetBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const off = subset.filter((p) => !p.auto);
      if (subset.length) runAuto(autoSetBtn, off.length ? off : [...subset], off.length > 0);
    });
  }

  // Force a fresh subset right now, without waiting for the refresh window.
  newSetBtn.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    try {
      const res = await fetch("/api/subset/reselect", { method: "POST" });
      if (!res.ok) return;
      applySubset(await res.json());
    } catch (e) {
      console.error(e);
      return;
    }
    if (subset.length === 0) return;
    index = 0;
    show(0);
    startTimer();
  });

  captionToggleBtn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const visible = captionToggleBtn.getAttribute("aria-pressed") !== "true";
    applyCaptionsVisible(visible);
    localStorage.setItem(CAPTION_KEY, String(visible));
  });

  // Click the path to copy it to the clipboard.
  // navigator.clipboard needs a secure context (https or localhost), which this
  // LAN-served-over-http app isn't, so fall back to the older execCommand copy.
  function legacyCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (e) {
      ok = false;
    }
    document.body.removeChild(ta);
    return ok;
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (e) {
        // fall through to legacy path
      }
    }
    return legacyCopy(text);
  }

  let copiedTimer = null;
  pathEl.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    if (!current) return;
    const ok = await copyToClipboard(current.rel_path);
    if (!ok) return;
    pathEl.classList.add("copied");
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => pathEl.classList.remove("copied"), 1200);
  });

  // Click the left half for previous, the right half for next.
  // Clicks on the overlay buttons are ignored (they stop propagation / are excluded).
  document.body.addEventListener("click", (ev) => {
    if (ev.target.closest("#controls")) return;
    if (ev.clientX < window.innerWidth / 2) goPrev();
    else goNext();
  });

  // Keyboard arrows as a bonus (handy when a keyboard is attached).
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") goPrev();
    else if (ev.key === "ArrowRight") goNext();
  });

  // Reveal the overlay on a tap or mouse movement; auto-hide after a bit. Not done with
  // CSS :hover, because a touchscreen that emulates a mouse (Raspberry Pi desktop)
  // leaves the pointer where the last tap was, so :hover would never end.
  let hideTimer = null;
  let shownAt = 0;
  function flashOverlay() {
    if (!overlay.classList.contains("show")) shownAt = performance.now();
    overlay.classList.add("show");
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => overlay.classList.remove("show"), 4000);
  }

  // The tap that reveals the buttons must not also press one (e.g. Delete): an
  // emulated mouse moves first, so the button is already there when the press lands.
  let pressArmed = false;
  document.addEventListener("pointerdown", () => {
    pressArmed = overlay.classList.contains("show") && performance.now() - shownAt > 300;
    flashOverlay();
  }, true);
  overlay.addEventListener("click", (ev) => {
    if (pressArmed || ev.detail === 0) return;   // detail 0 = pressed from the keyboard
    ev.stopPropagation();
    ev.preventDefault();
  }, true);

  // Ignore moves that go nowhere: browsers send those when the page changes underneath.
  let lastX = null, lastY = null;
  document.addEventListener("pointermove", (ev) => {
    if (ev.screenX === lastX && ev.screenY === lastY) return;
    lastX = ev.screenX;
    lastY = ev.screenY;
    flashOverlay();
  });

  start();
})();
