/* ============================================================
   Drone Performance Calculator — frontend
   This file contains NO calculation formulas.
   All physics live on the server in app.py.
   This client:
     1. Loads component presets via /api/components
     2. Maps the user's dropdown selection into the flat input
        shape /api/calculate expects
     3. Renders results from the server's response
   ============================================================ */

(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const csrf = window.CSRF_TOKEN || "";

  // Holds preset data loaded from the server
  let presets = { motor: [], esc: [], battery: [], prop: [], airframe: [] };
  let lastResult = null;
  let lastInputs = null;
  let powerChart = null;

  // ---------- API helper ----------
  async function api(path, opts = {}) {
    const headers = Object.assign(
      { "Content-Type": "application/json", "X-CSRFToken": csrf },
      opts.headers || {}
    );
    const res = await fetch(path, { credentials: "same-origin", ...opts, headers });
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error("API " + res.status + (text ? ": " + text.slice(0, 200) : ""));
    }
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) return res.json();
    return res;
  }

  // ---------- Load component presets ----------
  async function loadPresets() {
    const data = await api("/api/components");
    presets = Object.assign({ motor: [], esc: [], battery: [], prop: [], airframe: [] }, data);
    fillSelect("airframeSel", presets.airframe);
    fillSelect("motorSel", presets.motor);
    fillSelect("escSel", presets.esc);
    fillSelect("batSel", presets.battery);
    fillSelect("propSel", presets.prop);
    refreshAllHints();
  }

  function fillSelect(id, list) {
    const sel = $(id);
    sel.innerHTML = "";
    list.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = c.name;
      sel.appendChild(opt);
    });
  }

  function getSel(kind, selectId) {
    const list = presets[kind] || [];
    const id = $(selectId).value;
    return list.find((c) => String(c.id) === String(id));
  }

  function refreshAllHints() {
    const af = getSel("airframe", "airframeSel");
    const m  = getSel("motor", "motorSel");
    const e  = getSel("esc", "escSel");
    const b  = getSel("battery", "batSel");
    const p  = getSel("prop", "propSel");
    $("airframeHint").textContent = af ? `AUW ${af.auw} kg · drag area ${af.cda}` : "";
    $("motorHint").textContent = m ? `${m.kv} Kv · ${m.power} W · ${m.thrust} g max` : "";
    $("escHint").textContent = e ? `${e.cont} A continuous · ${e.burst} A burst` : "";
    $("batHint").textContent = b ? `${b.cells}S · ${b.cap} mAh · ${b.c}C` : "";
    $("propHint").textContent = p ? `${p.diam}" × ${p.pitch}" pitch` : "";
    if (af) $("auw").value = af.auw;
  }

  ["airframeSel", "motorSel", "escSel", "batSel", "propSel"].forEach((id) => {
    document.addEventListener("change", (e) => {
      if (e.target && e.target.id === id) refreshAllHints();
    });
  });

  // ---------- Build flat inputs for /api/calculate ----------
  function buildInputs() {
    const af = getSel("airframe", "airframeSel");
    const m  = getSel("motor", "motorSel");
    const e  = getSel("esc", "escSel");
    const b  = getSel("battery", "batSel");
    const p  = getSel("prop", "propSel");
    if (!af || !m || !e || !b || !p) {
      throw new Error("Pick a value in every dropdown first.");
    }
    return {
      auw: parseFloat($("auw").value) || af.auw,
      cda: af.cda,
      n_motors: parseInt($("motorCount").value, 10),
      kv: m.kv,
      motor_power: m.power,
      motor_thrust: m.thrust,
      esc_cont: e.cont,
      esc_burst: e.burst,
      cells: b.cells,
      capacity: b.cap,
      c_rating: b.c,
      prop_diam: p.diam,
      prop_pitch: p.pitch,
      target_speed: parseFloat($("targetSpeed").value),
    };
  }

  // ---------- Run analysis ----------
  async function runAnalysis() {
    let payload;
    try { payload = buildInputs(); }
    catch (err) { $("status").textContent = err.message; return; }

    $("status").textContent = "Calculating…";
    $("runBtn").disabled = true;
    try {
      const result = await api("/api/calculate", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (result.error) throw new Error(result.error);
      lastResult = result;
      lastInputs = payload;
      renderResults(result);
      renderPowerChart(result);
      renderTwr(result);
      $("status").textContent = "";
    } catch (err) {
      $("status").textContent = "Error: " + err.message;
    } finally {
      $("runBtn").disabled = false;
    }
  }

  // ---------- Render results ----------
  function colorFor(name) {
    return name === "green" ? "ok" : name === "red" ? "bad" : name === "yellow" ? "warn" : "";
  }

  function renderResults(r) {
    const grid = $("resultGrid");
    grid.innerHTML = "";

    const tl = r.traffic_lights;
    const cards = [
      { label: "Static TWR", value: r.twr_static.toFixed(2) + ":1",
        sub: r.twr_classification, cls: classifyColor(r.twr_static) },
      { label: "Effective TWR @ target", value: r.twr_at_speed.toFixed(2) + ":1",
        sub: "after drag", cls: classifyColor(r.twr_at_speed) },
      { label: "Max static thrust", value: r.max_static_thrust_kg.toFixed(2) + " kg",
        sub: "total all motors", cls: "" },
      { label: "Predicted max speed", value: r.max_speed_kmh.toFixed(0) + " km/h",
        sub: "thrust- or ESC-limited", cls: "" },

      { label: "Hover power", value: r.hover.P_elec.toFixed(0) + " W", cls: "" },
      { label: "Hover current/motor", value: r.hover.I_per_motor.toFixed(1) + " A",
        sub: "Total " + r.hover.I_total.toFixed(1) + " A", cls: "" },
      { label: "Hover flight time", value: r.hover_min.toFixed(1) + " min",
        sub: "to 80% DoD", cls: "" },

      { label: "Cruise power @ " + r.target_kmh + " km/h",
        value: r.cruise.P_elec.toFixed(0) + " W", cls: "" },
      { label: "Cruise current/motor",
        value: r.cruise.I_per_motor.toFixed(1) + " A",
        sub: "Total " + r.cruise.I_total.toFixed(1) + " A", cls: "" },
      { label: "Cruise flight time", value: r.cruise_min.toFixed(1) + " min",
        sub: "to 80% DoD", cls: "" },

      { label: "ESC load (cruise)", value: r.esc_load_cruise_pct.toFixed(0) + "%",
        sub: "of continuous rating", cls: colorFor(tl.esc) },
      { label: "ESC load (burst)", value: r.esc_load_burst_pct.toFixed(0) + "%",
        sub: "1.4× transient", cls: colorFor(tl.esc) },
      { label: "Motor load", value: r.motor_load_pct.toFixed(0) + "%",
        sub: "of rated power", cls: colorFor(tl.motor) },
      { label: "Battery load", value: r.bat_load_cruise_pct.toFixed(0) + "%",
        sub: "of " + r.bat_max_A.toFixed(0) + " A max", cls: colorFor(tl.battery) },
    ];

    cards.forEach((c) => {
      const card = document.createElement("div");
      card.className = "result-card " + c.cls;
      card.innerHTML =
        '<div class="label">' + c.label + "</div>" +
        '<div class="value">' + c.value + "</div>" +
        (c.sub ? '<div class="sub">' + c.sub + "</div>" : "");
      grid.appendChild(card);
    });
  }

  function classifyColor(twr) {
    if (twr < 1.3) return "bad";
    if (twr < 2.0) return "warn";
    if (twr <= 5.0) return "ok";
    if (twr <= 8.0) return "warn";
    return "bad";
  }

  // ---------- Charts ----------
  function renderPowerChart(r) {
    const ctx = $("chartPower").getContext("2d");
    if (powerChart) powerChart.destroy();
    powerChart = new Chart(ctx, {
      type: "line",
      data: {
        labels: r.chart.speeds,
        datasets: [
          { label: "Total electrical power (W)", data: r.chart.total_power,
            borderColor: "#45d0ff", backgroundColor: "rgba(69,208,255,0.15)",
            fill: false, tension: 0.25, pointRadius: 0, borderWidth: 2 },
          { label: "Induced power (W)", data: r.chart.induced_power,
            borderColor: "#8a7bff", backgroundColor: "rgba(138,123,255,0.15)",
            fill: false, tension: 0.25, pointRadius: 0, borderWidth: 2 },
          { label: "Parasite power (W)", data: r.chart.parasite_power,
            borderColor: "#ffb547", backgroundColor: "rgba(255,181,71,0.15)",
            fill: false, tension: 0.25, pointRadius: 0, borderWidth: 2 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: true,
        plugins: { legend: { labels: { color: "#e7ecf7" } } },
        scales: {
          x: { title: { display: true, text: "Speed (km/h)", color: "#93a0c2" },
               ticks: { color: "#93a0c2" }, grid: { color: "#243154" } },
          y: { title: { display: true, text: "Power (W)", color: "#93a0c2" },
               ticks: { color: "#93a0c2" }, grid: { color: "#243154" } },
        },
      },
    });
  }

  // ---------- TWR advisor ----------
  function renderTwr(r) {
    const panel = $("twrPanel");
    const twr = r.twr_static;
    const klass = r.twr_classification;
    const colorVar = twr < 1.3 ? "red" : twr < 2.0 ? "orange"
      : twr < 3.0 ? "green" : twr < 5.0 ? "blue"
      : twr < 8.0 ? "purple" : "grey";
    const advice = adviceFor(klass);
    panel.innerHTML =
      '<div class="twr-num" style="color: var(--' + colorVar + ')">' +
        twr.toFixed(2) + ":1</div>" +
      '<div class="twr-class"><strong>' + klass + "</strong></div>" +
      '<p class="muted" style="margin-top:10px">' + advice + "</p>" +
      '<p class="muted">Effective TWR at ' + r.target_kmh + ' km/h (after drag): ' +
        '<strong>' + r.twr_at_speed.toFixed(2) + ":1</strong></p>";
  }

  function adviceFor(klass) {
    const map = {
      "Unflyable": "Won't lift off cleanly. Either reduce weight, use a bigger prop, or pick a stronger motor.",
      "Sluggish":  "Will fly but feel heavy. Acceptable for slow camera platforms; bad for any acro or wind.",
      "Balanced":  "The sweet spot for cinelifters and photo platforms — smooth, controllable, efficient.",
      "Agile":     "Great freestyle / sport feel. Responsive without being twitchy.",
      "Twitchy":   "Race-spec. Very responsive — needs experienced thumbs and good rate tuning.",
      "Extreme":   "Beyond useful for most pilots. Hard to fly smoothly even with low rates."
    };
    return map[klass] || "";
  }

  // ---------- Diagnose ----------
  async function runDiagnose() {
    const payload = {
      time_to_failure_s: parseFloat($("diagTime").value),
      lead_length_cm: parseFloat($("diagLeads").value),
      capacitor: $("diagCap").value === "yes",
      prop_balanced: $("diagProp").value === "yes",
      motor_temp: $("diagTemp").value,
      esc_brand_tier: $("diagBrand").value,
    };
    if (lastInputs) payload.context = lastInputs;
    try {
      const data = await api("/api/diagnose", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const out = $("diagResult");
      out.classList.add("shown");
      out.innerHTML = "<h4>Diagnosis</h4>" + data.report_html;
    } catch (err) {
      const out = $("diagResult");
      out.classList.add("shown");
      out.textContent = "Error: " + err.message;
    }
  }

  // ---------- Save / load projects ----------
  async function saveProject() {
    if (!lastInputs) { alert("Run an analysis before saving."); return; }
    const dlg = $("saveDialog");
    $("saveName").value = "";
    dlg.showModal();
    dlg.addEventListener("close", async function onClose() {
      dlg.removeEventListener("close", onClose);
      if (dlg.returnValue !== "ok") return;
      const name = $("saveName").value.trim() || "Untitled";
      const config = {
        airframe_id: parseInt($("airframeSel").value, 10),
        motor_id: parseInt($("motorSel").value, 10),
        esc_id: parseInt($("escSel").value, 10),
        battery_id: parseInt($("batSel").value, 10),
        prop_id: parseInt($("propSel").value, 10),
        n_motors: parseInt($("motorCount").value, 10),
        auw: parseFloat($("auw").value),
        target_speed: parseFloat($("targetSpeed").value),
      };
      try {
        await api("/api/projects", {
          method: "POST",
          body: JSON.stringify({ name: name, config: config }),
        });
        await refreshProjects();
      } catch (err) { alert("Save failed: " + err.message); }
    }, { once: true });
  }

  async function refreshProjects() {
    try {
      const list = await api("/api/projects");
      const box = $("savedList");
      box.innerHTML = "";
      if (!list.length) {
        box.innerHTML = '<div class="muted" style="font-size:12px; margin-top:8px">No saved projects yet.</div>';
        return;
      }
      list.forEach((p) => {
        const row = document.createElement("div");
        row.className = "saved-item";
        const name = document.createElement("span");
        name.textContent = p.name;
        const actions = document.createElement("span");
        const loadB = document.createElement("button");
        loadB.textContent = "Load";
        loadB.onclick = () => loadProject(p.id);
        const delB = document.createElement("button");
        delB.textContent = "Delete";
        delB.style.color = "var(--red)";
        delB.style.marginLeft = "6px";
        delB.onclick = () => deleteProject(p.id);
        actions.appendChild(loadB);
        actions.appendChild(delB);
        row.appendChild(name);
        row.appendChild(actions);
        box.appendChild(row);
      });
    } catch (err) {
      console.warn("refreshProjects:", err);
    }
  }

  async function loadProject(id) {
    try {
      const p = await api("/api/projects/" + id);
      const c = p.config || {};
      if (c.airframe_id) $("airframeSel").value = c.airframe_id;
      if (c.motor_id) $("motorSel").value = c.motor_id;
      if (c.esc_id) $("escSel").value = c.esc_id;
      if (c.battery_id) $("batSel").value = c.battery_id;
      if (c.prop_id) $("propSel").value = c.prop_id;
      if (c.n_motors) $("motorCount").value = c.n_motors;
      if (c.auw) $("auw").value = c.auw;
      if (c.target_speed) $("targetSpeed").value = c.target_speed;
      refreshAllHints();
      runAnalysis();
    } catch (err) { alert("Load failed: " + err.message); }
  }

  async function deleteProject(id) {
    if (!confirm("Delete this saved project?")) return;
    try {
      await api("/api/projects/" + id, { method: "DELETE" });
      await refreshProjects();
    } catch (err) { alert("Delete failed: " + err.message); }
  }

  // ---------- PDF export ----------
  async function exportPdf() {
    if (!lastInputs) { alert("Run an analysis before exporting."); return; }
    try {
      const res = await fetch("/api/export-pdf", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ inputs: lastInputs, project_name: "Drone Spec" }),
      });
      if (!res.ok) throw new Error("PDF export failed (" + res.status + ")");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "drone_spec_sheet.pdf";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) { alert(err.message); }
  }

  // ---------- Tabs ----------
  function initTabs() {
    document.querySelectorAll(".tab").forEach((t) => {
      t.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach((x) => x.classList.remove("active"));
        t.classList.add("active");
        $("tab-" + t.dataset.tab).classList.add("active");
      });
    });
  }

  // ---------- Init ----------
  async function init() {
    initTabs();
    try { await loadPresets(); } catch (e) { $("status").textContent = "Failed to load presets: " + e.message; }
    refreshProjects();
    $("runBtn").addEventListener("click", runAnalysis);
    $("saveBtn").addEventListener("click", saveProject);
    $("loadBtn").addEventListener("click", refreshProjects);
    $("pdfBtn").addEventListener("click", exportPdf);
    $("diagBtn").addEventListener("click", runDiagnose);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
