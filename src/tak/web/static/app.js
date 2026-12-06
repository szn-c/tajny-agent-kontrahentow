/* TAK – Tajny Agent Kontrahentów: Minimalist Local Desktop UI */
(function () {
  "use strict";

  const state = {
    trades: [],
    projects: [],
    activeProject: null,
    contractors: [],
    selectedContractorIds: new Set(),
    lastAuditReports: [],
  };

  const el = (id) => document.getElementById(id);

  function escapeHtml(raw) {
    if (raw === null || raw === undefined) return "";
    return String(raw)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, kind = "info") {
    const box = document.createElement("div");
    box.className = `toast ${kind}`;
    box.textContent = message;
    el("toastContainer").appendChild(box);
    setTimeout(() => box.remove(), 4200);
  }

  async function api(url, options = {}) {
    const resp = await fetch(url, options);
    const contentType = resp.headers.get("content-type") || "";
    const isJson = contentType.includes("application/json");
    const body = isJson ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const detail = (body && body.detail) || (typeof body === "string" ? body : resp.statusText);
      throw new Error(detail || `HTTP ${resp.status}`);
    }
    return body;
  }

  function openModal(title, htmlContent) {
    el("modalTitle").textContent = title;
    el("modalBody").innerHTML = htmlContent;
    el("modalBackdrop").classList.remove("hidden");
  }

  function closeModal() {
    el("modalBackdrop").classList.add("hidden");
    el("modalBody").innerHTML = "";
  }

  function statusBadge(status) {
    const st = (status || "").toUpperCase();
    if (st === "PASS" || st === "VALID" || st === "CZYNNY" || st === "AKTYWNA") {
      return `<span class="badge badge-pass">${escapeHtml(st)}</span>`;
    }
    if (st === "WARN" || st === "OCZEKUJE" || st === "ZWOLNIONY") {
      return `<span class="badge badge-warn">${escapeHtml(st)}</span>`;
    }
    if (st === "FAIL" || st === "INVALID" || st === "NIEZAREJESTROWANY" || st.includes("UWAGA")) {
      return `<span class="badge badge-fail">${escapeHtml(st)}</span>`;
    }
    return `<span class="badge badge-neutral">${escapeHtml(st || "—")}</span>`;
  }

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });
  }

  // ── Projects & Templates ───────────────────────────────────────────────

  function packagesToLines(packages) {
    return (packages || [])
      .map((p) => `${p.code} | ${p.name} | ${(p.doc_subfolders || []).join(", ")} | ${p.docs_url || ""}`)
      .join("\n");
  }

  function linesToPackages(text) {
    const out = [];
    for (const rawLine of (text || "").split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line) continue;
      const parts = line.split("|").map((s) => s.trim());
      if (!parts[0]) continue;
      out.push({
        code: parts[0].toUpperCase(),
        name: parts[1] || parts[0].toUpperCase(),
        doc_subfolders: (parts[2] || "").split(",").map((s) => s.trim()).filter(Boolean),
        docs_url: parts[3] || "",
      });
    }
    return out;
  }

  async function loadTrades() {
    state.trades = await api("/api/trades");
    const filterSel = el("filterTrade");
    filterSel.innerHTML = `<option value="">Wszystkie branże</option>` +
      state.trades.map((t) => `<option value="${escapeHtml(t.code)}">${escapeHtml(t.code)} – ${escapeHtml(t.name)}</option>`).join("");
  }

  async function loadProjects(selectCode = null) {
    state.projects = await api("/api/projects");
    const sel = el("activeProjectSelect");
    if (state.projects.length === 0) {
      sel.innerHTML = `<option value="">Brak projektów</option>`;
      state.activeProject = null;
    } else {
      sel.innerHTML = state.projects
        .map((p) => `<option value="${escapeHtml(p.project_code)}">${escapeHtml(p.project_code)} – ${escapeHtml(p.project_name)}</option>`)
        .join("");
      const chosen =
        selectCode ||
        (state.activeProject && state.projects.find((p) => p.project_code === state.activeProject.project_code)?.project_code) ||
        state.projects[0].project_code;
      sel.value = chosen;
      state.activeProject = state.projects.find((p) => p.project_code === chosen) || null;
    }
    syncActiveProjectUI();
  }

  function syncActiveProjectUI() {
    const proj = state.activeProject;
    const badge = el("projectModeBadge");
    const tabNda = el("tabBtnNda");

    if (!proj) {
      badge.className = "badge badge-neutral";
      badge.textContent = "Brak projektu";
      tabNda.classList.add("hidden");
      el("editProjectEmpty").classList.remove("hidden");
      el("editProjectForm").classList.add("hidden");
      el("auditModeHint").textContent = "Utwórz projekt w zakładce 3, aby uruchomić audyt RFQ.";
      el("registryTbody").innerHTML = "";
      return;
    }

    if (proj.requires_nda) {
      badge.className = "badge badge-nda";
      badge.textContent = "TRYB POUFNY (NDA – 2 etapy)";
      tabNda.classList.remove("hidden");
      el("auditModeHint").textContent =
        "Tryb NDA aktywny: sprawdzane są frazy zakazane, sumy SHA-256 wzorców NDA, pojedynczy adresat i placeholdery [...].";
    } else {
      badge.className = "badge badge-std";
      badge.textContent = "TRYB STANDARDOWY (bez NDA)";
      tabNda.classList.add("hidden");
      if (el("tab-nda").classList.contains("active")) switchTab("contractors");
      el("auditModeHint").textContent =
        "Tryb bez NDA (1 etap): sprawdzane są kod pakietu, izolacja adresatów (brak zbiorczego Do/DW), placeholdery [...] i aktualność dat.";
    }

    // Populate package dropdowns
    const pkgOptions = (proj.packages || []).length
      ? proj.packages.map((p) => `<option value="${escapeHtml(p.code)}">${escapeHtml(p.code)} – ${escapeHtml(p.name)}</option>`).join("")
      : state.trades.map((t) => `<option value="${escapeHtml(t.code)}">${escapeHtml(t.code)} – ${escapeHtml(t.name)}</option>`).join("");
    el("bulkPackageSelect").innerHTML = pkgOptions;
    el("ndaApprovePkg").innerHTML = pkgOptions;

    // Populate edit project form
    el("editProjectEmpty").classList.add("hidden");
    el("editProjectForm").classList.remove("hidden");
    el("editProjCode").value = proj.project_code;
    el("editProjName").value = proj.project_name;
    el("editProjOfferDl").value = proj.deadlines?.offer_deadline || "";
    el("editProjNdaDl").value = proj.deadlines?.nda_deadline || "";
    el("editProjNdaDlWrap").classList.toggle("hidden", !proj.requires_nda);
    el("editProjSenderName").value = proj.sender_name || "";
    el("editProjSenderEmail").value = proj.sender_email || "";
    el("editProjPackages").value = packagesToLines(proj.packages);
    el("editProjNdaSection").classList.toggle("hidden", !proj.requires_nda);
    el("editProjForbidden").value = (proj.stage1_forbidden_terms || []).join(", ");
    el("ndaRefList").innerHTML = (proj.nda_reference_files || []).length
      ? proj.nda_reference_files
          .map((f) => `<li><strong>${escapeHtml(f.filename)}</strong> <span class="mono">${escapeHtml(f.sha256)}</span></li>`)
          .join("")
      : "<li class='muted'>Brak wgranych plików wzorcowych NDA.</li>";

    loadRegistryRows();
  }

  // ── Contractors & Search ───────────────────────────────────────────────

  async function loadContractors() {
    const params = new URLSearchParams({
      q: el("filterQuery").value.trim(),
      trade: el("filterTrade").value,
      voivodeship: el("filterVoivodeship").value.trim(),
      min_rating: el("filterRating").value,
      status: el("filterStatus").value,
      only_with_offers: el("filterOnlyOffers").checked ? "true" : "false",
    });
    state.contractors = await api(`/api/contractors?${params.toString()}`);
    renderContractors();
  }

  function renderContractors() {
    const tbody = el("contractorsTbody");
    if (!state.contractors.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="muted">Brak kontrahentów spełniających kryteria. Dodaj firmę po NIP/KRS lub zaimportuj CSV/XLSX.</td></tr>`;
      return;
    }

    tbody.innerHTML = state.contractors
      .map((c) => {
        const checked = state.selectedContractorIds.has(c.id) ? "checked" : "";
        const primary = c.contacts && c.contacts[0] ? c.contacts[0] : null;
        const tradesHtml = (c.trades || [])
          .map((t) => `<span class="badge badge-neutral">${escapeHtml(t.trade_code)}</span> ${escapeHtml(t.scope_tags || "")}`)
          .join("<br/>");
        const statusTag =
          c.status === "quarantine"
            ? `<span class="badge badge-warn">Kwarantanna</span>`
            : c.status === "blacklisted"
            ? `<span class="badge badge-fail">Czarna lista</span>`
            : "";

        return `
          <tr>
            <td><input type="checkbox" class="row-select" data-id="${c.id}" ${checked} /></td>
            <td>
              <strong>${escapeHtml(c.name)}</strong> ${statusTag}
              <div class="muted">${escapeHtml(c.legal_form || "")}</div>
              ${primary ? `<div class="muted">${escapeHtml(primary.email || primary.phone || "")}</div>` : ""}
            </td>
            <td class="mono">
              ${c.nip ? `NIP: ${escapeHtml(c.nip)}<br/>` : ""}
              ${c.krs ? `KRS: ${escapeHtml(c.krs)}` : ""}
            </td>
            <td>${escapeHtml(c.city || "—")}<div class="muted">${escapeHtml(c.voivodeship || "")}</div></td>
            <td>${tradesHtml || "<span class='muted'>—</span>"}</td>
            <td>
              ${c.vat_status ? `VAT: ${statusBadge(c.vat_status)}<br/>` : ""}
              ${c.krs_status ? `KRS: ${statusBadge(c.krs_status)}` : ""}
            </td>
            <td>${"★".repeat(c.rating || 0) || "<span class='muted'>—</span>"}</td>
            <td>${c.rfq_count} / <strong>${c.offer_count}</strong></td>
            <td>
              <div class="btn-group">
                <button class="btn btn-secondary btn-sm btn-view-c" data-id="${c.id}">Karta / Historia</button>
                ${c.status === "quarantine" ? `<button class="btn btn-primary btn-sm btn-promote-c" data-id="${c.id}">Zatwierdź</button>` : ""}
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    updateBulkBar();
  }

  function updateBulkBar() {
    const count = state.selectedContractorIds.size;
    el("bulkCount").textContent = String(count);
    el("bulkBar").classList.toggle("hidden", count === 0);
  }

  function openContractorFormModal(existing = null) {
    const c = existing || {};
    const primary = (c.contacts && c.contacts[0]) || {};
    const primaryTrade = (c.trades && c.trades[0]) || {};
    const tradeOpts = state.trades
      .map(
        (t) =>
          `<option value="${escapeHtml(t.code)}" ${primaryTrade.trade_code === t.code ? "selected" : ""}>${escapeHtml(t.code)} – ${escapeHtml(t.name)}</option>`
      )
      .join("");

    openModal(
      c.id ? `Edycja: ${c.name}` : "Dodaj kontrahenta + Weryfikacja KRS / Biała Lista VAT",
      `
      <form id="contractorForm" class="form-stack">
        <div class="nda-box">
          <strong>Automatyczne uzupełnienie i weryfikacja z rejestrów publicznych (wyłącznie po NIP/KRS):</strong>
          <div class="grid-2-tight">
            <label>NIP (10 cyfr)<input id="cfNip" value="${escapeHtml(c.nip || "")}" placeholder="np. 5252344078" /></label>
            <label>KRS (10 cyfr)<input id="cfKrs" value="${escapeHtml(c.krs || "")}" placeholder="np. 0000006865" /></label>
          </div>
          <div class="btn-group">
            <button type="button" id="btnVerifyNipKrs" class="btn btn-primary btn-sm">Pobierz z KRS i Białej Listy VAT</button>
            <span id="cfVerifyMsg" class="muted"></span>
          </div>
        </div>

        <div class="grid-2-tight">
          <label>Nazwa firmy*<input id="cfName" required value="${escapeHtml(c.name || "")}" /></label>
          <label>Forma prawna<input id="cfLegalForm" value="${escapeHtml(c.legal_form || "")}" /></label>
        </div>
        <div class="grid-2-tight">
          <label>Województwo<input id="cfWoj" value="${escapeHtml(c.voivodeship || "")}" placeholder="np. mazowieckie" /></label>
          <label>Miasto<input id="cfCity" value="${escapeHtml(c.city || "")}" /></label>
        </div>
        <label>Adres<input id="cfAddress" value="${escapeHtml(c.address || "")}" /></label>
        <div class="grid-2-tight">
          <label>Branża główna<select id="cfTradeCode"><option value="">— wybierz —</option>${tradeOpts}</select></label>
          <label>Szczegółowy zakres / technologia<input id="cfScopeTags" value="${escapeHtml(primaryTrade.scope_tags || "")}" placeholder="np. żelbet, ściany szczelinowe" /></label>
        </div>
        <div class="grid-2-tight">
          <label>Osoba kontaktowa<input id="cfContactName" value="${escapeHtml(primary.full_name || "")}" /></label>
          <label>E-mail ofertowy<input id="cfContactEmail" type="email" value="${escapeHtml(primary.email || "")}" /></label>
        </div>
        <div class="grid-2-tight">
          <label>Telefon<input id="cfContactPhone" value="${escapeHtml(primary.phone || "")}" /></label>
          <label>Ocena współpracy (0–5)<input id="cfRating" type="number" min="0" max="5" value="${Number(c.rating || 0)}" /></label>
        </div>
        <div class="grid-2-tight">
          <label>Status w bazie
            <select id="cfStatus">
              <option value="active" ${c.status === "active" || !c.status ? "selected" : ""}>Aktywny</option>
              <option value="quarantine" ${c.status === "quarantine" ? "selected" : ""}>Kwarantanna</option>
              <option value="blacklisted" ${c.status === "blacklisted" ? "selected" : ""}>Czarna lista</option>
            </select>
          </label>
          <label>Sposób reprezentacji (z KRS)<input id="cfRepRule" value="${escapeHtml(c.representation_rule || "")}" /></label>
        </div>
        <input type="hidden" id="cfRegon" value="${escapeHtml(c.regon || "")}" />
        <input type="hidden" id="cfVatStatus" value="${escapeHtml(c.vat_status || "")}" />
        <input type="hidden" id="cfKrsStatus" value="${escapeHtml(c.krs_status || "")}" />
        <label>Notatki<textarea id="cfNotes" rows="2">${escapeHtml(c.notes || "")}</textarea></label>
        <div class="btn-group">
          <button type="submit" class="btn btn-primary">${c.id ? "Zapisz zmiany" : "Zapisz firmę w bazie"}</button>
        </div>
      </form>
      `
    );

    let lastProfile = null;
    el("btnVerifyNipKrs").addEventListener("click", async () => {
      const nip = el("cfNip").value.trim();
      const krs = el("cfKrs").value.trim();
      el("cfVerifyMsg").textContent = "Odpytywanie rejestrów...";
      try {
        const prof = await api("/api/registry/verify", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ nip, krs, force_refresh: false }),
        });
        lastProfile = prof;
        if (prof.name) el("cfName").value = prof.name;
        if (prof.nip) el("cfNip").value = prof.nip;
        if (prof.krs) el("cfKrs").value = prof.krs;
        if (prof.regon) el("cfRegon").value = prof.regon;
        if (prof.legal_form) el("cfLegalForm").value = prof.legal_form;
        if (prof.voivodeship) el("cfWoj").value = prof.voivodeship;
        if (prof.city) el("cfCity").value = prof.city;
        if (prof.address) el("cfAddress").value = prof.address;
        if (prof.representation_rule) el("cfRepRule").value = prof.representation_rule;
        el("cfVatStatus").value = prof.vat_status || "";
        el("cfKrsStatus").value = prof.krs_status || "";
        const repsText = (prof.vat_representatives || []).map((r) => `${r.name} (${r.role})`).join(", ");
        el("cfVerifyMsg").textContent =
          `OK • VAT: ${prof.vat_status || "—"} • KRS: ${prof.krs_status || "—"}` +
          (prof.from_cache ? " (cache)" : "") +
          (repsText ? ` • Osoby: ${repsText}` : "");
      } catch (err) {
        el("cfVerifyMsg").textContent = `Błąd: ${err.message}`;
        showToast(err.message, "error");
      }
    });

    el("contractorForm").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const tradeCode = el("cfTradeCode").value;
      const scopeTags = el("cfScopeTags").value.trim();
      const payload = {
        name: el("cfName").value.trim(),
        nip: el("cfNip").value.trim(),
        krs: el("cfKrs").value.trim(),
        regon: el("cfRegon").value.trim(),
        legal_form: el("cfLegalForm").value.trim(),
        voivodeship: el("cfWoj").value.trim(),
        city: el("cfCity").value.trim(),
        address: el("cfAddress").value.trim(),
        representation_rule: el("cfRepRule").value.trim(),
        vat_status: el("cfVatStatus").value.trim(),
        krs_status: el("cfKrsStatus").value.trim(),
        rating: Number(el("cfRating").value || 0),
        status: el("cfStatus").value,
        notes: el("cfNotes").value.trim(),
        pkd_codes: lastProfile ? lastProfile.pkd_codes : c.pkd_codes || [],
        representatives: lastProfile
          ? lastProfile.vat_representatives?.length
            ? lastProfile.vat_representatives
            : lastProfile.krs_board_roles
          : c.representatives || [],
        trades: tradeCode ? [{ trade_code: tradeCode, scope_tags: scopeTags }] : [],
        contacts: [
          {
            full_name: el("cfContactName").value.trim(),
            email: el("cfContactEmail").value.trim(),
            phone: el("cfContactPhone").value.trim(),
            is_primary: true,
          },
        ],
      };
      try {
        if (c.id) {
          await api(`/api/contractors/${c.id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          showToast("Zaktualizowano kartę kontrahenta.", "success");
        } else {
          await api("/api/contractors", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          showToast("Dodano kontrahenta do bazy.", "success");
        }
        closeModal();
        loadContractors();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  async function openContractorDetailModal(cid) {
    const c = await api(`/api/contractors/${cid}`);
    const repsHtml = (c.representatives || []).length
      ? c.representatives.map((r) => `<li>${escapeHtml(r.name)} (${escapeHtml(r.role)})</li>`).join("")
      : "<li class='muted'>Brak odczytanych osób</li>";
    const pkdHtml = (c.pkd_codes || []).slice(0, 6)
      .map((p) => `<span class="badge badge-neutral mono">${escapeHtml(p.code)}</span> ${escapeHtml(p.description)}`)
      .join("<br/>");
    const historyHtml = (c.history || []).length
      ? c.history
          .map(
            (h) => `
          <tr>
            <td><strong>${escapeHtml(h.project_code)}</strong> / ${escapeHtml(h.package_code)}</td>
            <td>${escapeHtml(h.sent_at)}</td>
            <td>${statusBadge(h.audit_status)}</td>
            <td>${statusBadge(h.nda_status)}</td>
            <td><input type="checkbox" class="hist-offer-chk" data-hid="${h.id}" ${h.offer_received ? "checked" : ""} /></td>
            <td><input type="number" step="0.01" class="hist-amount-inp" data-hid="${h.id}" value="${h.offer_amount_pln ?? ""}" style="width:110px" /></td>
            <td><button class="btn btn-secondary btn-sm btn-save-hist" data-hid="${h.id}">Zapisz</button></td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="7" class="muted">Brak historii zapytań dla tej firmy.</td></tr>`;

    openModal(
      `${c.name} – Karta i Historia Współpracy`,
      `
      <div class="form-stack">
        <div class="grid-2-tight">
          <div>
            <strong>Dane rejestrowe</strong>
            <div class="mono mt-8">NIP: ${escapeHtml(c.nip || "—")} | KRS: ${escapeHtml(c.krs || "—")} | REGON: ${escapeHtml(c.regon || "—")}</div>
            <div>VAT: ${statusBadge(c.vat_status)} &nbsp; KRS: ${statusBadge(c.krs_status)}</div>
            <div class="muted mt-8">${escapeHtml(c.address || "")}</div>
            <div class="mt-8"><a href="https://wyszukiwarka-krs.ms.gov.pl/" target="_blank" rel="noopener noreferrer">Otwórz wyszukiwarkę eKRS (PDF)</a></div>
          </div>
          <div>
            <strong>Reprezentacja</strong>
            <div class="muted mt-8">${escapeHtml(c.representation_rule || "Brak danych o sposobie reprezentacji.")}</div>
            <ul class="simple-list">${repsHtml}</ul>
          </div>
        </div>
        ${pkdHtml ? `<div><strong>Główne kody PKD:</strong><div class="mt-8">${pkdHtml}</div></div>` : ""}

        <div>
          <h4>Historia zapytań i złożonych ofert</h4>
          <div class="table-wrap">
            <table class="data-table compact">
              <thead>
                <tr><th>Projekt / Pakiet</th><th>Data</th><th>Audyt</th><th>NDA</th><th>Oferta?</th><th>Kwota [PLN]</th><th></th></tr>
              </thead>
              <tbody>${historyHtml}</tbody>
            </table>
          </div>
        </div>

        <div class="btn-group">
          <button id="btnDetailEdit" class="btn btn-primary btn-sm">Edytuj firmę</button>
          <button id="btnDetailReverify" class="btn btn-secondary btn-sm">Odśwież KRS / VAT</button>
          <button id="btnDetailDelete" class="btn btn-danger btn-sm">Usuń z bazy</button>
        </div>
      </div>
      `
    );

    el("btnDetailEdit").addEventListener("click", () => openContractorFormModal(c));
    el("btnDetailReverify").addEventListener("click", async () => {
      if (!c.nip && !c.krs) {
        showToast("Brak NIP lub KRS do weryfikacji.", "error");
        return;
      }
      try {
        const prof = await api("/api/registry/verify", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ nip: c.nip, krs: c.krs, force_refresh: true }),
        });
        await api(`/api/contractors/${c.id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: prof.name || c.name,
            nip: prof.nip || c.nip,
            krs: prof.krs || c.krs,
            regon: prof.regon || c.regon,
            legal_form: prof.legal_form || c.legal_form,
            address: prof.address || c.address,
            voivodeship: prof.voivodeship || c.voivodeship,
            city: prof.city || c.city,
            representation_rule: prof.representation_rule || c.representation_rule,
            representatives: prof.vat_representatives?.length ? prof.vat_representatives : prof.krs_board_roles,
            pkd_codes: prof.pkd_codes,
            vat_status: prof.vat_status,
            krs_status: prof.krs_status,
            last_verified_at: prof.checked_at,
          }),
        });
        showToast("Odświeżono dane z rejestrów.", "success");
        openContractorDetailModal(c.id);
        loadContractors();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    el("btnDetailDelete").addEventListener("click", async () => {
      await api(`/api/contractors/${c.id}`, { method: "DELETE" });
      showToast("Usunięto kontrahenta.", "success");
      closeModal();
      loadContractors();
    });

    document.querySelectorAll(".btn-save-hist").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const hid = btn.dataset.hid;
        const chk = document.querySelector(`.hist-offer-chk[data-hid="${hid}"]`);
        const amt = document.querySelector(`.hist-amount-inp[data-hid="${hid}"]`);
        await api(`/api/history/${hid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            offer_received: chk.checked,
            offer_amount_pln: amt.value ? Number(amt.value) : null,
          }),
        });
        showToast("Zapisano status oferty.", "success");
        loadContractors();
      });
    });
  }

  function openImportModal() {
    openModal(
      "Import kontrahentów z pliku CSV / XLSX",
      `
      <form id="importForm" class="form-stack">
        <p class="muted">Obsługiwane kolumny: Nazwa, NIP, KRS, Branża, Zakres, Województwo, Miasto, E-mail, Telefon, Kontakt, Ocena, Uwagi.</p>
        <label>Plik .csv lub .xlsx*<input id="importFileInp" type="file" accept=".csv,.xlsx" required /></label>
        <label>Status startowy dla nowych firm
          <select id="importStatusSel">
            <option value="quarantine">Kwarantanna (do weryfikacji)</option>
            <option value="active">Aktywny (od razu w bazie głównej)</option>
          </select>
        </label>
        <button type="submit" class="btn btn-primary">Importuj plik</button>
      </form>
      `
    );
    el("importForm").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const file = el("importFileInp").files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file);
      fd.append("default_status", el("importStatusSel").value);
      try {
        const res = await api("/api/contractors/import", { method: "POST", body: fd });
        showToast(`Zaimportowano: ${res.inserted} nowych, ${res.updated} zaktualizowanych.`, "success");
        closeModal();
        loadContractors();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  function openAnonymousQueriesModal() {
    const tradeOpts = state.trades
      .map((t) => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.code)} – ${escapeHtml(t.name)}</option>`)
      .join("");
    openModal(
      "Generator 100% anonimowych zapytań (Google / LLM)",
      `
      <div class="form-stack">
        <p class="muted">Bezpieczeństwo NDA: generator nie ma dostępu do żadnych danych przetargu – tworzy wyłącznie zapytania branżowo-regionalne.</p>
        <div class="grid-2-tight">
          <label>Branża<select id="aqTrade">${tradeOpts}</select></label>
          <label>Zakres / technologia<input id="aqScope" placeholder="np. płyta fundamentowa, ściany szczelinowe" /></label>
          <label>Województwo<input id="aqWoj" placeholder="np. małopolskie" /></label>
          <label>Miasto<input id="aqCity" placeholder="np. Kraków" /></label>
        </div>
        <button id="btnGenAq" class="btn btn-primary">Generuj zapytania</button>
        <div id="aqResultBox" class="hidden form-stack">
          <label>Gotowy prompt dla AI / LLM (kliknij, aby skopiować)<textarea id="aqPromptOut" rows="6" readonly></textarea></label>
          <div id="aqQueriesList"></div>
        </div>
      </div>
      `
    );
    el("btnGenAq").addEventListener("click", async () => {
      const res = await api("/api/contractors/search-queries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          trade_name: el("aqTrade").value,
          scope: el("aqScope").value,
          voivodeship: el("aqWoj").value,
          city: el("aqCity").value,
        }),
      });
      el("aqResultBox").classList.remove("hidden");
      el("aqPromptOut").value = res.llm_prompt;
      el("aqQueriesList").innerHTML = res.queries
        .map((q) => `<div class="audit-item mono">${escapeHtml(q)}</div>`)
        .join("");
    });
  }

  // ── RFQ Audit & Registry .xlsx ─────────────────────────────────────────

  async function runAuditFiles(fileList) {
    if (!state.activeProject) {
      showToast("Najpierw wybierz lub utwórz projekt.", "error");
      return;
    }
    const fd = new FormData();
    fd.append("stage", el("auditStageSelect").value);
    for (const f of fileList) fd.append("files", f);
    try {
      const res = await api(`/api/projects/${state.activeProject.project_code}/audit`, {
        method: "POST",
        body: fd,
      });
      state.lastAuditReports = res.reports || [];
      renderAuditReports();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderAuditReports() {
    const list = el("auditResultsList");
    const previewTbody = el("commitPreviewTbody");
    if (!state.lastAuditReports.length) {
      list.innerHTML = "";
      el("auditCommitBox").classList.add("hidden");
      return;
    }

    list.innerHTML = state.lastAuditReports
      .map((r) => {
        const checksHtml = (r.checks || [])
          .map((c) => `<li>${statusBadge(c.status)} <strong>${escapeHtml(c.label)}:</strong> ${escapeHtml(c.details)}</li>`)
          .join("");
        return `
          <div class="audit-item">
            <div class="card-head-row">
              <strong>${escapeHtml(r.source_filename)}</strong>
              ${statusBadge(r.status)}
            </div>
            <ul class="simple-list">${checksHtml}</ul>
          </div>
        `;
      })
      .join("");

    const rowsToCommit = state.lastAuditReports.filter((r) => r.suggested_row);
    el("auditCommitBox").classList.toggle("hidden", rowsToCommit.length === 0);
    previewTbody.innerHTML = rowsToCommit
      .map((r, idx) => {
        const sr = r.suggested_row;
        return `
          <tr data-ridx="${idx}">
            <td><input type="checkbox" class="commit-chk" ${r.status !== "FAIL" ? "checked" : ""} /></td>
            <td><input class="commit-pkg" value="${escapeHtml(sr.package_code)}" style="width:85px" /></td>
            <td><input class="commit-comp" value="${escapeHtml(sr.company_name)}" /></td>
            <td><input class="commit-nip" value="${escapeHtml(sr.nip)}" style="width:105px" /></td>
            <td><input class="commit-email" value="${escapeHtml(sr.email)}" /></td>
            <td>${statusBadge(sr.audit_status)}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadRegistryRows() {
    if (!state.activeProject) return;
    const data = await api(`/api/projects/${state.activeProject.project_code}/registry`);
    const tbody = el("registryTbody");
    if (!data.rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted">Rejestr_RFQ.xlsx jest pusty.</td></tr>`;
      return;
    }
    tbody.innerHTML = data.rows
      .map(
        (r) => `
      <tr>
        <td><strong>${escapeHtml(r.package_code)}</strong></td>
        <td>${escapeHtml(r.company_name)}</td>
        <td class="mono">${escapeHtml(r.email)}</td>
        <td>${escapeHtml(r.stage)}</td>
        <td>${statusBadge(r.audit_status)}</td>
        <td>${statusBadge(r.nda_status)}</td>
        <td>${escapeHtml(r.offer_received)} ${r.offer_amount_pln ? `(${escapeHtml(r.offer_amount_pln)} PLN)` : ""}</td>
      </tr>`
      )
      .join("");
  }

  // ── NDA Gate ───────────────────────────────────────────────────────────

  async function runNdaInspect(file) {
    if (!state.activeProject || !state.activeProject.requires_nda) {
      showToast("Aktywny projekt nie używa NDA.", "error");
      return;
    }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("company_name", el("ndaCompanyHint").value.trim());
    try {
      const res = await api(`/api/projects/${state.activeProject.project_code}/nda/inspect`, {
        method: "POST",
        body: fd,
      });
      const sigsHtml = (res.signatures || [])
        .map(
          (s) => `
        <div class="audit-item">
          <div>${statusBadge(s.status)} <strong>${escapeHtml(s.signer_name || "Brak CN")}</strong> (${escapeHtml(s.signer_organization || "—")})</div>
          <div class="muted">Wystawca: ${escapeHtml(s.issuer_name || "—")} • Alg: ${escapeHtml(s.digest_algorithm || "—")}${s.ber_indefinite_length ? " • BER nieokreślona dł." : ""}</div>
          ${(s.warnings || []).length ? `<div class="muted">${escapeHtml(s.warnings.join(" | "))}</div>` : ""}
        </div>`
        )
        .join("");

      const reg = res.registry_profile;
      const regHtml = reg
        ? `
        <div class="audit-item">
          <div><strong>KRS/VAT:</strong> ${escapeHtml(reg.name)} • VAT ${statusBadge(reg.vat_status)} • KRS ${statusBadge(reg.krs_status)}</div>
          <div class="muted mt-8"><strong>Sposób reprezentacji:</strong> ${escapeHtml(reg.representation_rule || "Brak danych")}</div>
          <div class="muted">Reprezentanci (VAT): ${escapeHtml((reg.vat_representatives || []).map((x) => `${x.name} (${x.role})`).join(", ") || "sprawdź w PDF eKRS")}</div>
          <div class="mt-8"><a href="${escapeHtml(reg.ekrs_url)}" target="_blank" rel="noopener noreferrer">Otwórz wyszukiwarkę eKRS</a></div>
        </div>`
        : `<div class="muted">${escapeHtml(res.registry_warning || "Nie znaleziono KRS/NIP w treści PDF lub brak połączenia z rejestrami.")}</div>`;

      el("ndaInspectResult").classList.remove("hidden");
      el("ndaInspectResult").innerHTML = `
        <div class="stack-list">
          <div>Zarchiwizowano jako: <strong class="mono">${escapeHtml(res.archived_filename)}</strong></div>
          <div class="mono">KRS: ${escapeHtml(res.identifiers.krs || "—")} | NIP: ${escapeHtml(res.identifiers.nip || "—")} | REGON: ${escapeHtml(res.identifiers.regon || "—")}</div>
          ${sigsHtml}
          ${regHtml}
        </div>
      `;
      el("chkNdaCrypto").checked = Boolean(res.has_valid_signature);
      el("ndaApproveCompany").value = res.resolved_company_name || "";
      el("ndaApproveNip").value = res.identifiers.nip || "";
      if (res.sender_hint && res.sender_hint.includes("@")) {
        const match = res.sender_hint.match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
        if (match) el("ndaApproveEmail").value = match[0];
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ── Drop zone wiring ───────────────────────────────────────────────────

  function wireDropZone(zoneId, inputId, onFiles) {
    const zone = el(zoneId);
    const inp = el(inputId);
    zone.addEventListener("click", () => inp.click());
    inp.addEventListener("change", () => {
      if (inp.files && inp.files.length) onFiles(inp.files);
      inp.value = "";
    });
    zone.addEventListener("dragover", (e) => {
      e.preventDefault();
      zone.classList.add("dragover");
    });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      if (e.dataTransfer?.files?.length) onFiles(e.dataTransfer.files);
    });
  }

  // ── Init & Event Listeners ─────────────────────────────────────────────

  async function init() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    el("modalCloseBtn").addEventListener("click", closeModal);
    el("modalBackdrop").addEventListener("click", (e) => {
      if (e.target === el("modalBackdrop")) closeModal();
    });

    el("btnQuickNewProject").addEventListener("click", () => switchTab("projects"));
    el("btnShutdown").addEventListener("click", async () => {
      await api("/api/shutdown", { method: "POST" }).catch(() => {});
      document.body.innerHTML =
        "<div style='padding:40px;font-family:sans-serif'><h2>Aplikacja TAK została zamknięta.</h2><p>Możesz zamknąć to okno.</p></div>";
    });

    el("activeProjectSelect").addEventListener("change", (e) => {
      state.activeProject = state.projects.find((p) => p.project_code === e.target.value) || null;
      syncActiveProjectUI();
    });

    // Contractors filters
    let searchTimer = null;
    el("filterQuery").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(loadContractors, 180);
    });
    ["filterTrade", "filterVoivodeship", "filterRating", "filterStatus", "filterOnlyOffers"].forEach((id) => {
      el(id).addEventListener("change", loadContractors);
    });

    el("contractorsTbody").addEventListener("change", (e) => {
      if (!e.target.classList.contains("row-select")) return;
      const cid = Number(e.target.dataset.id);
      if (e.target.checked) state.selectedContractorIds.add(cid);
      else state.selectedContractorIds.delete(cid);
      updateBulkBar();
    });

    el("contractorsTbody").addEventListener("click", async (e) => {
      const viewBtn = e.target.closest(".btn-view-c");
      if (viewBtn) {
        openContractorDetailModal(Number(viewBtn.dataset.id));
        return;
      }
      const promoteBtn = e.target.closest(".btn-promote-c");
      if (promoteBtn) {
        await api(`/api/contractors/${promoteBtn.dataset.id}/status`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: "active" }),
        });
        showToast("Przeniesiono kontrahenta do bazy głównej.", "success");
        loadContractors();
      }
    });

    el("selectAllRows").addEventListener("change", (e) => {
      if (e.target.checked) state.contractors.forEach((c) => state.selectedContractorIds.add(c.id));
      else state.selectedContractorIds.clear();
      renderContractors();
    });

    el("btnClearSelection").addEventListener("click", () => {
      state.selectedContractorIds.clear();
      el("selectAllRows").checked = false;
      renderContractors();
    });

    el("btnAddContractor").addEventListener("click", () => openContractorFormModal(null));
    el("btnOpenImport").addEventListener("click", openImportModal);
    el("btnOpenQueries").addEventListener("click", openAnonymousQueriesModal);
    el("btnExportCsv").addEventListener("click", () => {
      const params = new URLSearchParams({
        q: el("filterQuery").value.trim(),
        trade: el("filterTrade").value,
        voivodeship: el("filterVoivodeship").value.trim(),
        min_rating: el("filterRating").value,
        status: el("filterStatus").value,
        only_with_offers: el("filterOnlyOffers").checked ? "true" : "false",
      });
      window.location.href = `/api/contractors/export?${params.toString()}`;
    });

    el("btnGenerateDrafts").addEventListener("click", async () => {
      if (!state.activeProject) {
        showToast("Najpierw wybierz lub utwórz projekt.", "error");
        return;
      }
      try {
        const res = await api(`/api/projects/${state.activeProject.project_code}/drafts/generate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            package_code: el("bulkPackageSelect").value,
            stage: Number(el("bulkStageSelect").value),
            contractor_ids: Array.from(state.selectedContractorIds),
          }),
        });
        const box = el("draftsResultBox");
        box.classList.remove("hidden");
        box.innerHTML =
          `<div class="card-head-row"><strong>Wygenerowane szkice .eml (${res.drafts.length})</strong></div>` +
          `<ul class="simple-list">` +
          res.drafts
            .map(
              (d) =>
                `<li>${escapeHtml(d.company_name)} (${escapeHtml(d.email)}) – <a href="${escapeHtml(d.download_url)}">Pobierz ${escapeHtml(d.filename)}</a></li>`
            )
            .join("") +
          `</ul>`;
        showToast(`Utworzono ${res.drafts.length} szkiców .eml.`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Tab 2: Audit & Registry
    wireDropZone("auditDropZone", "auditFileInput", runAuditFiles);
    el("btnRefreshRegistry").addEventListener("click", loadRegistryRows);
    el("btnDownloadRegistry").addEventListener("click", () => {
      if (!state.activeProject) return;
      window.location.href = `/api/projects/${state.activeProject.project_code}/registry/download`;
    });

    el("btnCommitRegistry").addEventListener("click", async () => {
      if (!state.activeProject) return;
      const rows = [];
      const candidates = state.lastAuditReports.filter((r) => r.suggested_row);
      document.querySelectorAll("#commitPreviewTbody tr").forEach((tr) => {
        if (!tr.querySelector(".commit-chk").checked) return;
        const base = candidates[Number(tr.dataset.ridx)].suggested_row;
        rows.push({
          ...base,
          package_code: tr.querySelector(".commit-pkg").value.trim().toUpperCase(),
          company_name: tr.querySelector(".commit-comp").value.trim(),
          nip: tr.querySelector(".commit-nip").value.trim(),
          email: tr.querySelector(".commit-email").value.trim(),
        });
      });
      if (!rows.length) {
        showToast("Zaznacz przynajmniej jeden wiersz do zapisu.", "error");
        return;
      }
      try {
        const res = await api(`/api/projects/${state.activeProject.project_code}/registry/commit`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rows }),
        });
        showToast(`Wpisano ${res.committed} pozycji do Rejestr_RFQ.xlsx.`, "success");
        loadRegistryRows();
        loadContractors();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Tab 3: Projects & Docx
    document.querySelectorAll('input[name="newProjNda"]').forEach((r) => {
      r.addEventListener("change", () => {
        const isNda = document.querySelector('input[name="newProjNda"]:checked').value === "1";
        el("newProjNdaDlWrap").classList.toggle("hidden", !isNda);
        el("newProjForbiddenWrap").classList.toggle("hidden", !isNda);
      });
    });

    el("newProjectForm").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const isNda = document.querySelector('input[name="newProjNda"]:checked').value === "1";
      try {
        const created = await api("/api/projects", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            project_code: el("newProjCode").value.trim(),
            project_name: el("newProjName").value.trim(),
            requires_nda: isNda,
            offer_deadline: el("newProjOfferDl").value,
            nda_deadline: isNda ? el("newProjNdaDl").value : "",
            sender_name: el("newProjSenderName").value.trim(),
            sender_email: el("newProjSenderEmail").value.trim(),
            sender_signature: el("newProjSignature").value.trim(),
            packages: linesToPackages(el("newProjPackages").value),
            stage1_forbidden_terms: isNda
              ? el("newProjForbidden").value.split(",").map((s) => s.trim()).filter(Boolean)
              : [],
          }),
        });
        showToast(`Utworzono projekt ${created.project_code}.`, "success");
        await loadProjects(created.project_code);
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    el("editProjectForm").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!state.activeProject) return;
      const updated = {
        ...state.activeProject,
        project_name: el("editProjName").value.trim(),
        sender_name: el("editProjSenderName").value.trim(),
        sender_email: el("editProjSenderEmail").value.trim(),
        deadlines: {
          offer_deadline: el("editProjOfferDl").value,
          nda_deadline: state.activeProject.requires_nda ? el("editProjNdaDl").value : "",
        },
        packages: linesToPackages(el("editProjPackages").value),
        stage1_forbidden_terms: state.activeProject.requires_nda
          ? el("editProjForbidden").value.split(",").map((s) => s.trim()).filter(Boolean)
          : [],
      };
      try {
        await api(`/api/projects/${state.activeProject.project_code}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(updated),
        });
        showToast("Zapisano konfigurację projektu.", "success");
        await loadProjects(state.activeProject.project_code);
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    el("ndaRefUploadInput").addEventListener("change", async (e) => {
      const file = e.target.files[0];
      if (!file || !state.activeProject) return;
      const fd = new FormData();
      fd.append("file", file);
      try {
        await api(`/api/projects/${state.activeProject.project_code}/nda-reference`, {
          method: "POST",
          body: fd,
        });
        showToast(`Dodano wzorzec NDA: ${file.name}.`, "success");
        await loadProjects(state.activeProject.project_code);
      } catch (err) {
        showToast(err.message, "error");
      }
      e.target.value = "";
    });

    el("btnSyncDocx").addEventListener("click", async () => {
      if (!state.activeProject) return;
      try {
        const res = await api(
          `/api/projects/${state.activeProject.project_code}/templates/update-deadlines`,
          { method: "POST" }
        );
        el("docxSyncResult").textContent = `Zaktualizowano i zwalidowano plików .docx: ${res.files.length}.`;
        showToast("Zaktualizowano terminy w szablonach .docx.", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Tab 4: NDA Gate
    wireDropZone("ndaDropZone", "ndaFileInput", (files) => runNdaInspect(files[0]));
    el("ndaApproveForm").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!state.activeProject) return;
      try {
        const res = await api(`/api/projects/${state.activeProject.project_code}/nda/approve`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            package_code: el("ndaApprovePkg").value,
            company_name: el("ndaApproveCompany").value.trim(),
            recipient_email: el("ndaApproveEmail").value.trim(),
            nip: el("ndaApproveNip").value.trim(),
            representation_basis: el("ndaApproveBasis").value,
            notes: el("ndaApproveNotes").value.trim(),
          }),
        });
        el("ndaApproveResult").innerHTML = `
          <div class="audit-item">
            ${statusBadge("PASS")} Odblokowano Etap 2!
            <a href="${escapeHtml(res.download_url)}">Pobierz szkic ${escapeHtml(res.draft_filename)}</a>
          </div>
        `;
        showToast("Zapisano NDA PASS i utworzono szkic Etapu 2.", "success");
        loadRegistryRows();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    await loadTrades();
    await loadProjects();
    await loadContractors();
  }

  document.addEventListener("DOMContentLoaded", () => {
    init().catch((err) => showToast(`Błąd inicjalizacji: ${err.message}`, "error"));
  });
})();
