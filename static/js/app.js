(() => {
  "use strict";

  const SYMPTOMS = [
    "Itching", "Burning / stinging", "Pain or tenderness", "Tingling before rash appeared",
    "Redness", "Dry, flaky skin", "Thick silvery scales", "Rough / leathery skin",
    "Blisters (fluid-filled)", "Pimples / pus bumps", "Blackheads / whiteheads",
    "Oozing or crusting", "Rash on one side of the body (band)", "Ring-shaped patch",
    "Raised welts / hives", "Swelling", "Spreading quickly", "Bleeding",
    "Mole changing shape/color", "Loss of skin color", "Fever", "Feeling unwell / tired",
    "Worse at night", "Triggered by new product/soap", "No symptoms",
  ];

  const $ = (id) => document.getElementById(id);
  const form = $("scanForm");
  const imageInput = $("imageInput");
  const cameraInput = $("cameraInput");
  const dropzone = $("dropzone");
  const preview = $("preview");
  const dropContent = $("dropContent");
  const clearBtn = $("clearImage");
  const analyzeBtn = $("analyzeBtn");
  const imageNote = $("imageNote");
  const formErrorBox = $("formErrorBox");
  const formError = $("formError");
  const retryBtn = $("retryBtn");
  const loading = $("loading");
  const loadingStep = $("loadingStep");
  const loadingElapsed = $("loadingElapsed");
  const cancelScan = $("cancelScan");
  const results = $("results");

  let selectedFile = null;
  let previewUrl = null;
  let activeController = null;
  let isSubmitting = false;

  // ---------- Build symptom chips ----------
  const chipBox = $("symptomChips");
  SYMPTOMS.forEach((s, i) => {
    const label = document.createElement("label");
    label.className = "chip";
    label.innerHTML = `<input type="checkbox" name="symptoms" id="sym${i}"><span></span>`;
    label.querySelector("input").value = s;
    label.querySelector("span").textContent = s;
    chipBox.appendChild(label);
  });

  // "No symptoms" is exclusive with the others
  chipBox.addEventListener("change", (e) => {
    const t = e.target;
    if (!t.checked) return;
    const boxes = chipBox.querySelectorAll("input");
    if (t.value === "No symptoms") boxes.forEach((b) => { if (b !== t) b.checked = false; });
    else boxes.forEach((b) => { if (b.value === "No symptoms") b.checked = false; });
  });

  // ---------- Sliders ----------
  ["itch", "pain"].forEach((id) => {
    const el = $(id), out = $(id + "Out");
    el.addEventListener("input", () => (out.textContent = el.value));
  });

  // ---------- Health check ----------
  fetch("/api/health").then((r) => r.json()).then((d) => {
    if (!d.api_key_configured) $("keyBanner").classList.remove("hidden");
  }).catch(() => {});

  // ---------- Image selection ----------
  function setFile(file) {
    if (!file) return;
    if (!file.type.startsWith("image/")) return showError("Please choose an image file (JPG, PNG or WEBP).");
    if (file.size > 10 * 1024 * 1024) return showError("Image is larger than 10 MB. Please choose a smaller one.");
    hideError();
    selectedFile = file;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(file);
    preview.src = previewUrl;
    preview.classList.remove("hidden");
    dropContent.classList.add("hidden");
    clearBtn.classList.remove("hidden");
    imageNote.classList.add("hidden");

    const probe = new Image();
    probe.onload = () => {
      if (Math.min(probe.naturalWidth, probe.naturalHeight) < 250) {
        imageNote.textContent = `Heads up: this photo is low resolution (${probe.naturalWidth}×${probe.naturalHeight}px). A closer, sharper photo gives better accuracy.`;
        imageNote.classList.remove("hidden");
      }
    };
    probe.src = previewUrl;
  }

  function clearFile() {
    selectedFile = null;
    if (previewUrl && results.classList.contains("hidden")) {
      URL.revokeObjectURL(previewUrl);
      previewUrl = null;
    }
    imageInput.value = "";
    cameraInput.value = "";
    preview.removeAttribute("src");
    preview.classList.add("hidden");
    dropContent.classList.remove("hidden");
    clearBtn.classList.add("hidden");
    imageNote.classList.add("hidden");
  }

  imageInput.addEventListener("change", () => setFile(imageInput.files[0]));
  cameraInput.addEventListener("change", () => setFile(cameraInput.files[0]));
  clearBtn.addEventListener("click", clearFile);

  ["dragenter", "dragover"].forEach((ev) =>
    dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) =>
    dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.remove("drag"); }));
  dropzone.addEventListener("drop", (e) => setFile(e.dataTransfer.files[0]));
  document.addEventListener("paste", (e) => {
    const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith("image/"));
    if (item) setFile(item.getAsFile());
  });

  // ---------- Errors ----------
  function showError(msg, allowRetry = false) {
    formError.textContent = msg;
    retryBtn.classList.toggle("hidden", !allowRetry);
    formErrorBox.classList.remove("hidden");
  }
  function hideError() {
    formErrorBox.classList.add("hidden");
    retryBtn.classList.add("hidden");
  }

  retryBtn.addEventListener("click", () => {
    if (!isSubmitting) form.requestSubmit();
  });

  cancelScan.addEventListener("click", () => {
    if (activeController) activeController.abort("cancelled");
  });

  // ---------- Submit ----------
  const STEPS = ["Checking image quality", "Looking for healthy skin signs", "Checking lesion morphology",
    "Correlating your symptoms", "Preparing your report"];
  const CLIENT_TIMEOUT_MS = 150_000;

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (isSubmitting) return;
    hideError();
    if (!selectedFile) return showError("Please upload a photo of the skin area first.");

    const fd = new FormData(form);
    fd.delete("image");
    fd.append("image", selectedFile);

    isSubmitting = true;
    analyzeBtn.disabled = true;
    results.classList.add("hidden");
    loading.classList.remove("hidden");
    $("scanImg").src = previewUrl;
    loading.scrollIntoView({ behavior: "smooth", block: "center" });

    let i = 0;
    const startTs = Date.now();
    loadingStep.textContent = STEPS[0];
    loadingElapsed.textContent = "Elapsed: 0s";
    const stepTimer = setInterval(() => {
      i = Math.min(i + 1, STEPS.length - 1);
      loadingStep.textContent = STEPS[i];
    }, 2800);
    const clockTimer = setInterval(() => {
      const s = Math.floor((Date.now() - startTs) / 1000);
      loadingElapsed.textContent = s >= 20 ? `Elapsed: ${s}s · trying backup model if busy…` : `Elapsed: ${s}s`;
    }, 1000);

    activeController = new AbortController();
    let timedOut = false;
    const timeoutId = setTimeout(() => { timedOut = true; activeController.abort("timeout"); }, CLIENT_TIMEOUT_MS);

    try {
      const MAX_CLIENT_ATTEMPTS = 2;
      let res = null;
      let data = null;
      for (let attempt = 1; attempt <= MAX_CLIENT_ATTEMPTS; attempt++) {
        res = await fetch("/api/analyze", { method: "POST", body: fd, signal: activeController.signal });
        data = await res.json().catch(() => null);
        const transient = res.status === 502 || res.status === 503 || res.status === 504 || (res.status === 500 && !data);
        if (transient && attempt < MAX_CLIENT_ATTEMPTS && !activeController.signal.aborted) {
          loadingStep.textContent = "Server busy — retrying with backup model…";
          await new Promise((r) => setTimeout(r, 1500));
          continue;
        }
        break;
      }
      if (!data) data = { error: "Unexpected server response. Please tap Retry." };
      if (!res.ok || data.error) throw new Error(data.error || `Server error ${res.status}`);
      renderResults(data.result);
    } catch (err) {
      if (err.name === "AbortError") {
        showError(
          timedOut
            ? "The request timed out. Please tap Retry — your photo and symptoms are kept."
            : "Scan cancelled.",
          timedOut
        );
      } else if (err instanceof TypeError) {
        showError("Could not reach the server. Check that run.bat / app.py is running and tap Retry.", true);
      } else {
        showError(err.message, true);
      }
      form.scrollIntoView({ behavior: "smooth" });
    } finally {
      clearTimeout(timeoutId);
      clearInterval(stepTimer);
      clearInterval(clockTimer);
      activeController = null;
      isSubmitting = false;
      loading.classList.add("hidden");
      analyzeBtn.disabled = false;
    }
  });

  // ---------- Render ----------
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const listHtml = (arr, cls = "list") => arr && arr.length
    ? `<ul class="${cls}">${arr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted">None noted.</p>`;

  const ICONS = {
    check: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>`,
    alert: `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>`,
    info: `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>`,
    home: `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/></svg>`,
    chart: `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="M7 16v-5"/><path d="M12 16V8"/><path d="M17 16v-3"/></svg>`,
    eye: `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>`,
    note: `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>`,
    refresh: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>`,
    print: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>`,
    pin: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/></svg>`,
  };

  const STATUS = {
    healthy: { label: "Healthy skin", color: "var(--green)" },
    condition_detected: { label: "Condition detected", color: "var(--red)" },
    uncertain: { label: "Uncertain result", color: "var(--amber)" },
  };
  const URGENCY = {
    self_care: { icon: ICONS.home, title: "Home care is likely sufficient" },
    see_doctor: { icon: ICONS.info, title: "Consider consulting a doctor or dermatologist" },
    urgent: { icon: ICONS.alert, title: "Seek medical care within 24 hours" },
  };

  function renderResults(r) {
    const st = STATUS[r.skin_status] || STATUS.uncertain;
    const ug = URGENCY[r.urgency] || URGENCY.see_doctor;
    const p = r.primary_condition;

    const qualityWarn = (!r.is_skin_image || r.image_quality === "poor")
      ? `<div class="banner warn">${ICONS.alert}<span>${!r.is_skin_image ? "This photo does not appear to clearly show skin." : "Image quality is poor."}
         ${esc(r.image_quality_notes)} Try a sharper, closer photo in natural light for a more reliable result.</span></div>` : "";

    const bars = [p, ...r.differential].map((c, idx) => `
      <div class="bar-row">
        <div class="bar-head"><span>${idx === 0 ? "Primary: " : ""}${esc(c.name)}</span><span class="bar-pct">${c.confidence}%</span></div>
        <div class="bar"><i data-w="${c.confidence}"></i></div>
        <p>${esc(c.reasoning)}</p>
      </div>`).join("") + (r.skin_status === "healthy" && (!r.differential || !r.differential.length)
        ? `<p class="muted small" style="margin-top:10px">No other concerning conditions detected.</p>` : "");

    const healthyBlock = r.healthy_skin_indicators && r.healthy_skin_indicators.length
      ? `<h3 style="margin-top:20px">${ICONS.check}Healthy skin signs</h3>${listHtml(r.healthy_skin_indicators, "list healthy-list")}` : "";

    results.innerHTML = `
      ${qualityWarn}
      <div class="card res-hero">
        <img src="${previewUrl}" alt="Analyzed skin photo" />
        <div>
          <span class="status ${esc(r.skin_status)}">${st.label}</span>
          <h2>${esc(p.name)}</h2>
          <p>${esc(r.summary)}</p>
          <div class="meta">
            <span class="tag">Severity: <b>${esc(r.severity)}</b></span>
            <span class="tag">Quality: <b>${esc(r.image_quality)}</b></span>
            ${r.model_used ? `<span class="tag">Model: <b>${esc(r.model_used)}</b></span>` : ""}
            ${r.cached ? `<span class="tag"><b>Instant (cached)</b></span>` : (typeof r.elapsed_sec === "number" ? `<span class="tag">Time: <b>${esc(r.elapsed_sec)}s</b></span>` : "")}
          </div>
        </div>
        <div class="ring" style="--p:${p.confidence};--c:${st.color}">
          <div><span><b>${p.confidence}%</b><small>confidence</small></span></div>
        </div>
      </div>

      <div class="urgency ${esc(r.urgency)}">
        ${ug.icon}
        <div class="urgency-body">
          <b>${ug.title}</b>${esc(r.when_to_see_doctor)}
          ${(r.urgency === "see_doctor" || r.urgency === "urgent") ? `<div><button type="button" class="btn btn-outline btn-sm urgency-cta" data-open-doctor>${ICONS.pin}<span>Find nearby dermatologist</span></button></div>` : ""}
        </div>
      </div>

      ${r.red_flags && r.red_flags.length ? `
      <div class="card red-card">
        <h3>${ICONS.alert}Warning signs noticed</h3>${listHtml(r.red_flags, "list red-list")}
      </div>` : ""}

      <div class="res-grid">
        <div class="card"><h3>${ICONS.chart}Assessment</h3>${bars}</div>
        <div class="card">
          <h3>${ICONS.eye}Visual observations</h3>${listHtml(r.visual_findings)}
          ${healthyBlock}
          <h3 style="margin-top:20px">${ICONS.note}Symptom correlation</h3><p class="muted" style="margin:0;font-size:.92rem">${esc(r.symptom_correlation)}</p>
        </div>
      </div>

      <div class="card"><h3>${ICONS.check}General care tips</h3>${listHtml(r.care_tips)}</div>

      <div class="res-actions">
        <button type="button" class="btn btn-primary" data-open-doctor>${ICONS.pin}<span>Find nearby dermatologist</span></button>
        <button class="btn btn-ghost" id="newScan">${ICONS.refresh}<span>New scan</span></button>
        <button class="btn btn-outline" onclick="window.print()">${ICONS.print}<span>Print / save report</span></button>
      </div>
      <p class="disclaimer">This screening result is for informational use only and is not a medical diagnosis.
        Please confirm with a qualified dermatologist.</p>`;

    results.classList.remove("hidden");
    requestAnimationFrame(() => {
      results.querySelectorAll(".bar i").forEach((b) => (b.style.width = b.dataset.w + "%"));
    });
    $("newScan").addEventListener("click", () => {
      results.classList.add("hidden");
      form.reset();
      clearFile();
      ["itch", "pain"].forEach((id) => ($(id + "Out").textContent = "0"));
      $("scan").scrollIntoView({ behavior: "smooth" });
    });
    results.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // ---------- Find nearby dermatologist modal ----------
  const doctorModal = $("doctorModal");
  const closeDoctorModal = $("closeDoctorModal");
  const useGpsBtn = $("useGpsBtn");
  const gpsBtnText = $("gpsBtnText");
  const mapsLink = $("mapsLink");
  const mapsLinkText = $("mapsLinkText");
  const gpsStatus = $("gpsStatus");
  const areaSearchForm = $("areaSearchForm");
  const areaInput = $("areaInput");

  function setGpsStatus(msg, kind = "") {
    gpsStatus.textContent = msg;
    gpsStatus.className = `gps-status${kind ? " " + kind : ""}`;
  }

  function openDoctorModal() {
    doctorModal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    closeDoctorModal.focus();
  }

  function closeModal() {
    doctorModal.classList.add("hidden");
    document.body.style.overflow = "";
  }

  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-open-doctor]")) openDoctorModal();
  });
  closeDoctorModal.addEventListener("click", closeModal);
  doctorModal.addEventListener("click", (e) => {
    if (e.target === doctorModal) closeModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !doctorModal.classList.contains("hidden")) closeModal();
  });

  useGpsBtn.addEventListener("click", () => {
    if (!navigator.geolocation) {
      return setGpsStatus("Geolocation is not supported by this browser. Use the button below or search by city/PIN.", "err");
    }
    useGpsBtn.disabled = true;
    gpsBtnText.textContent = "Finding your location…";
    setGpsStatus("Requesting location permission from your browser…");

    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const lat = pos.coords.latitude.toFixed(5);
        const lng = pos.coords.longitude.toFixed(5);
        mapsLink.href = `https://www.google.com/maps/search/dermatologist/@${lat},${lng},14z`;
        mapsLinkText.textContent = "Open dermatologists at my location";
        mapsLink.classList.remove("btn-outline");
        mapsLink.classList.add("btn-primary");
        useGpsBtn.classList.remove("btn-primary");
        useGpsBtn.classList.add("btn-outline");
        setGpsStatus(`Location found (${lat}, ${lng}). Tap "Open dermatologists at my location" to view clinics on Maps.`, "ok");
        gpsBtnText.textContent = "Update my location";
        useGpsBtn.disabled = false;
      },
      (err) => {
        const msgs = {
          1: "Location permission was denied. You can still tap \"Open dermatologists in Maps\" or enter your city / PIN below.",
          2: "Could not determine your location right now. Try searching by city or PIN code below.",
          3: "Location request timed out. Try again or search by city / PIN code below.",
        };
        setGpsStatus(msgs[err.code] || "Location unavailable. Search by city / PIN code below.", "err");
        gpsBtnText.textContent = "Use my current location";
        useGpsBtn.disabled = false;
      },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 }
    );
  });

  areaSearchForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const q = areaInput.value.trim();
    const query = q ? `dermatologist in ${q}` : "dermatologist near me";
    const url = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`;
    window.open(url, "_blank", "noopener,noreferrer");
  });

  // ---------- Auto-hide header on scroll down, show on scroll up ----------
  const siteHeader = document.querySelector(".nav");
  if (siteHeader) {
    let lastScrollY = Math.max(0, window.scrollY || 0);
    let ticking = false;
    const DELTA = 6;
    const SHOW_AT_TOP = 60;

    function updateHeader() {
      const y = Math.max(0, window.scrollY || 0);
      const modalOpen = doctorModal && !doctorModal.classList.contains("hidden");
      if (y <= SHOW_AT_TOP || modalOpen || siteHeader.matches(":focus-within")) {
        siteHeader.classList.remove("nav-hidden");
        lastScrollY = y;
      } else if (Math.abs(y - lastScrollY) >= DELTA) {
        if (y > lastScrollY) {
          siteHeader.classList.add("nav-hidden");
        } else {
          siteHeader.classList.remove("nav-hidden");
        }
        lastScrollY = y;
      }
      ticking = false;
    }

    window.addEventListener("scroll", () => {
      if (!ticking) {
        ticking = true;
        requestAnimationFrame(updateHeader);
      }
    }, { passive: true });
  }
})();
