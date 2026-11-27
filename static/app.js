const state = {
  overview: null,
  currentTab: "repos",
  explorerPath: "",
  pollTimer: null,
};

function fmtBytes(bytes) {
  if (!bytes) return "0 o";
  const units = ["o", "Ko", "Mo", "Go", "To"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

function fmtDate(iso) {
  if (!iso) return "Jamais";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.message || `Erreur HTTP ${res.status}`);
  }
  return data;
}

function setTab(tabName) {
  state.currentTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "explorer") {
    loadExplorer(state.explorerPath);
  }
}

function openExplorerAt(folderName) {
  state.explorerPath = folderName || "";
  setTab("explorer");
}

function statusBadge(repo) {
  if (repo.active_task) {
    return `<span class="badge badge-blue">${escapeHtml(repo.active_task)}</span>`;
  }
  if (repo.paused) {
    return `<span class="badge badge-gray">En pause</span>`;
  }
  if (repo.status === "error") {
    return `<span class="badge badge-red">Erreur</span>`;
  }
  if (repo.status === "no_release") {
    return `<span class="badge badge-gray">Aucune release</span>`;
  }
  if (repo.status === "up_to_date") {
    return repo.last_release_prerelease
      ? `<span class="badge badge-yellow">Pre-release</span>`
      : `<span class="badge badge-green">À jour</span>`;
  }
  return `<span class="badge badge-gray">En attente</span>`;
}

function renderOverview() {
  const ov = state.overview;
  if (!ov) return;

  const { repos, webhooks, settings, status, logs } = ov;
  document.getElementById("reposCountTab").textContent = String(repos.length);
  document.getElementById("savedSizeTab").textContent = fmtBytes(status.total_saved_bytes);
  document.getElementById("webhookCountBadge").textContent = String(
    webhooks.filter((w) => w.enabled).length
  );

  const cronDot = document.getElementById("cronDot");
  const cronText = document.getElementById("cronText");
  if (!settings.scheduler_enabled) {
    cronDot.className = "status-dot dot-gray";
    cronText.textContent = "Cron : désactivé";
  } else if (status.is_checking_all || status.active_downloads_count > 0) {
    cronDot.className = "status-dot dot-yellow";
    cronText.textContent = "Vérification / téléchargement...";
  } else {
    cronDot.className = "status-dot dot-green";
    cronText.textContent = `Cron : ${settings.check_interval_minutes} min`;
  }

  document.getElementById("summaryText").textContent = `${repos.length} dépôt(s) • ${status.total_saved_files} fichier(s) (${fmtBytes(status.total_saved_bytes)})`;
  document.getElementById("nextCheckText").textContent = status.next_check_at
    ? `Prochaine vérif : ${fmtDate(status.next_check_at)}`
    : "Vérif auto : désactivée";

  const container = document.getElementById("reposContainer");
  if (!repos.length) {
    container.innerHTML = `<div class="empty-state">Aucun dépôt surveillé pour l'instant. Collez un lien GitHub ci-dessus pour commencer.</div>`;
  } else {
    container.innerHTML = repos
      .map((r) => {
        const tagBadge = r.last_release_tag
          ? `<a class="badge badge-blue" href="${escapeHtml(r.last_release_url || r.html_url)}" target="_blank" rel="noreferrer">${escapeHtml(r.last_release_tag)}</a>`
          : `<span class="badge badge-gray">Aucun tag</span>`;

        return `
        <article class="repo-card">
          <div class="repo-main">
            <div class="repo-title-row">
              <a class="repo-link" href="${escapeHtml(r.html_url)}" target="_blank" rel="noreferrer">${escapeHtml(r.full_name)}</a>
              ${tagBadge}
              ${statusBadge(r)}
            </div>
            <div class="repo-meta">
              <span>Dossier : <code>/saved/${escapeHtml(r.folder_name)}</code></span>
              <span>Dernière vérif : ${fmtDate(r.last_checked_at)}</span>
              <span>Publiée : ${fmtDate(r.last_release_published_at)}</span>
              <span>Stocké : ${r.saved_files_count} fichier(s) (${fmtBytes(r.saved_bytes)})</span>
            </div>
            ${r.last_error ? `<div class="repo-error">${escapeHtml(r.last_error)}</div>` : ""}
          </div>
          <div class="repo-actions">
            <button class="btn btn-secondary btn-sm" onclick="checkRepo('${r.id}')" ${r.active_task ? "disabled" : ""}>Vérifier</button>
            <button class="btn btn-secondary btn-sm" onclick="openExplorerAt('${escapeHtml(r.folder_name)}')">Fichiers</button>
            <button class="btn btn-secondary btn-sm" onclick="togglePrerelease('${r.id}', ${!r.include_prereleases})">
              ${r.include_prereleases ? "Pre-rel : Oui" : "Pre-rel : Non"}
            </button>
            <button class="btn btn-secondary btn-sm" onclick="togglePause('${r.id}', ${!r.paused})">
              ${r.paused ? "Reprendre" : "Pause"}
            </button>
            <button class="btn btn-danger-outline btn-sm" onclick="deleteRepo('${r.id}', '${escapeHtml(r.full_name)}')">Supprimer</button>
          </div>
        </article>`;
      })
      .join("");
  }

  const logsEl = document.getElementById("logsContainer");
  if (!logs.length) {
    logsEl.innerHTML = `<div class="subtitle">Aucun événement récent.</div>`;
  } else {
    logsEl.innerHTML = logs
      .map((l) => {
        const cls = l.level === "error" ? "badge-red" : l.level === "success" ? "badge-green" : "badge-gray";
        return `
        <div class="log-item">
          <span class="log-ts">${fmtDate(l.ts)}</span>
          <span class="badge ${cls}">${escapeHtml(l.level)}</span>
          <span>${l.repo ? `<strong>${escapeHtml(l.repo)}</strong> — ` : ""}${escapeHtml(l.message)}</span>
        </div>`;
      })
      .join("");
  }

  renderWebhooksList();
}

function renderWebhooksList() {
  const hooks = state.overview?.webhooks || [];
  const el = document.getElementById("webhooksList");
  if (!hooks.length) {
    el.innerHTML = `<div class="subtitle">Aucun webhook configuré.</div>`;
    return;
  }
  el.innerHTML = hooks
    .map((h) => {
      const statusBadgeHtml =
        h.last_status === "ok"
          ? `<span class="badge badge-green">${escapeHtml(h.last_message || "OK")}</span>`
          : h.last_status === "error"
          ? `<span class="badge badge-red">${escapeHtml(h.last_message || "Erreur")}</span>`
          : `<span class="badge badge-gray">Non testé</span>`;
      return `
      <div class="webhook-row">
        <div class="webhook-info">
          <div>
            <strong>${escapeHtml(h.name)}</strong>
            <span class="badge badge-blue">${escapeHtml(h.format)}</span>
            ${statusBadgeHtml}
          </div>
          <div class="webhook-url">${escapeHtml(h.url)}</div>
        </div>
        <div class="repo-actions">
          <button class="btn btn-secondary btn-sm" type="button" onclick="testWebhook('${h.id}')">Tester</button>
          <button class="btn btn-secondary btn-sm" type="button" onclick="toggleWebhook('${h.id}', ${!h.enabled})">${h.enabled ? "Actif" : "Inactif"}</button>
          <button class="btn btn-danger-outline btn-sm" type="button" onclick="deleteWebhook('${h.id}')">Supprimer</button>
        </div>
      </div>`;
    })
    .join("");
}

async function loadOverview() {
  state.overview = await api("/api/overview");
  renderOverview();

  const hasActive =
    state.overview.status.is_checking_all || state.overview.status.active_downloads_count > 0;
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(loadOverview, hasActive ? 1500 : 10000);
}

async function loadExplorer(path) {
  try {
    const data = await api(`/api/files?path=${encodeURIComponent(path || "")}`);
    state.explorerPath = data.current_path;

    const crumbs = document.getElementById("breadcrumbs");
    crumbs.innerHTML = data.breadcrumbs
      .map(
        (c, i) =>
          `${i > 0 ? '<span class="crumb-sep">/</span>' : ""}<button class="crumb-btn" type="button" onclick="loadExplorer('${escapeHtml(c.path)}')">${escapeHtml(c.name)}</button>`
      )
      .join("");

    const body = document.getElementById("explorerBody");
    if (!data.entries.length) {
      body.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:24px;">Dossier vide.</td></tr>`;
      return;
    }

    body.innerHTML = data.entries
      .map((item) => {
        const nameCell = item.is_dir
          ? `<button class="folder-link" type="button" onclick="loadExplorer('${escapeHtml(item.path)}')">📁 ${escapeHtml(item.name)}</button>`
          : `<span>📄 ${escapeHtml(item.name)}</span>`;
        const typeCell = item.is_dir ? `Dossier (${item.items_count} fich.)` : "Fichier";
        const actions = item.is_dir
          ? `<button class="btn btn-danger-outline btn-sm" type="button" onclick="deleteFile('${escapeHtml(item.path)}', true)">Supprimer</button>`
          : `
            ${item.previewable ? `<button class="btn btn-secondary btn-sm" type="button" onclick="previewFile('${escapeHtml(item.path)}')">Aperçu</button>` : ""}
            <a class="btn btn-primary btn-sm" href="/api/files/download?path=${encodeURIComponent(item.path)}">Télécharger</a>
            <button class="btn btn-danger-outline btn-sm" type="button" onclick="deleteFile('${escapeHtml(item.path)}', false)">Supprimer</button>
          `;
        return `
        <tr>
          <td>${nameCell}</td>
          <td>${escapeHtml(typeCell)}</td>
          <td>${fmtBytes(item.size)}</td>
          <td>${fmtDate(item.modified_at)}</td>
          <td class="col-actions">${actions}</td>
        </tr>`;
      })
      .join("");
  } catch (err) {
    if (path) {
      loadExplorer("");
    }
  }
}

window.checkRepo = async (id) => {
  await api(`/api/repos/${id}/check`, { method: "POST" });
  await loadOverview();
};

window.togglePrerelease = async (id, val) => {
  await api(`/api/repos/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ include_prereleases: val }),
  });
  await loadOverview();
};

window.togglePause = async (id, val) => {
  await api(`/api/repos/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ paused: val }),
  });
  await loadOverview();
};

window.deleteRepo = async (id, name) => {
  if (!confirm(`Retirer ${name} de la surveillance ?`)) return;
  const delFiles = confirm(`Supprimer aussi les fichiers téléchargés dans /saved pour ${name} ?`);
  await api(`/api/repos/${id}?delete_files=${delFiles}`, { method: "DELETE" });
  await loadOverview();
};

window.testWebhook = async (id) => {
  const res = await api(`/api/webhooks/${id}/test`, { method: "POST" });
  await loadOverview();
  alert(res.ok ? `Webhook OK : ${res.message}` : `Échec webhook : ${res.message}`);
};

window.toggleWebhook = async (id, enabled) => {
  await api(`/api/webhooks/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ enabled }),
  });
  await loadOverview();
};

window.deleteWebhook = async (id) => {
  if (!confirm("Supprimer ce webhook ?")) return;
  await api(`/api/webhooks/${id}`, { method: "DELETE" });
  await loadOverview();
};

window.loadExplorer = loadExplorer;
window.openExplorerAt = openExplorerAt;

window.previewFile = async (path) => {
  const data = await api(`/api/files/preview?path=${encodeURIComponent(path)}`);
  document.getElementById("previewTitle").textContent = data.name;
  document.getElementById("previewContent").textContent = data.content + (data.truncated ? "\n\n[Aperçu tronqué à 256 Ko]" : "");
  document.getElementById("previewModal").classList.remove("hidden");
};

window.deleteFile = async (path, isDir) => {
  if (!confirm(`Supprimer ${isDir ? "le dossier" : "le fichier"} "${path}" ?`)) return;
  await api(`/api/files?path=${encodeURIComponent(path)}`, { method: "DELETE" });
  await loadExplorer(state.explorerPath);
  await loadOverview();
};

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});

document.getElementById("addRepoForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("repoInput");
  const fb = document.getElementById("addFeedback");
  const pre = document.getElementById("includePrereleasesInput").checked;
  fb.className = "form-feedback";
  fb.textContent = "";
  try {
    const res = await api("/api/repos", {
      method: "POST",
      body: JSON.stringify({ url: input.value, include_prereleases: pre, check_immediately: true }),
    });
    input.value = "";
    fb.className = "form-feedback success";
    fb.textContent = `Dépôt ${res.repo.full_name} ajouté. Vérification en cours...`;
    await loadOverview();
  } catch (err) {
    fb.className = "form-feedback error";
    fb.textContent = err.message;
  }
});

document.getElementById("checkAllBtn").addEventListener("click", async () => {
  await api("/api/check-all", { method: "POST" });
  await loadOverview();
});

document.getElementById("refreshExplorerBtn").addEventListener("click", () => {
  loadExplorer(state.explorerPath);
});

const settingsModal = document.getElementById("settingsModal");
document.getElementById("openWebhooksBtn").addEventListener("click", () => {
  if (state.overview) {
    const s = state.overview.settings;
    document.getElementById("intervalInput").value = s.check_interval_minutes;
    document.getElementById("schedulerEnabledInput").checked = s.scheduler_enabled;
    document.getElementById("autoDownloadInput").checked = s.auto_download;
    document.getElementById("sourceFallbackInput").checked = s.download_source_if_no_assets;
    document.getElementById("tokenInput").value = "";
    document.getElementById("tokenInput").placeholder = s.github_token_set
      ? `Actuel : ${s.github_token_preview}`
      : "Optionnel (ghp_...)";
  }
  settingsModal.classList.remove("hidden");
});

document.getElementById("closeSettingsBtn").addEventListener("click", () => {
  settingsModal.classList.add("hidden");
});

document.getElementById("closePreviewBtn").addEventListener("click", () => {
  document.getElementById("previewModal").classList.add("hidden");
});

[settingsModal, document.getElementById("previewModal")].forEach((modal) => {
  modal.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.add("hidden");
  });
});

document.getElementById("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    check_interval_minutes: Number(document.getElementById("intervalInput").value) || 15,
    scheduler_enabled: document.getElementById("schedulerEnabledInput").checked,
    auto_download: document.getElementById("autoDownloadInput").checked,
    download_source_if_no_assets: document.getElementById("sourceFallbackInput").checked,
  };
  const tok = document.getElementById("tokenInput").value.trim();
  if (tok) payload.github_token = tok;
  await api("/api/settings", { method: "PATCH", body: JSON.stringify(payload) });
  await loadOverview();
  settingsModal.classList.add("hidden");
});

document.getElementById("clearTokenBtn").addEventListener("click", async () => {
  await api("/api/settings", { method: "PATCH", body: JSON.stringify({ github_token: "__CLEAR__" }) });
  await loadOverview();
  document.getElementById("tokenInput").placeholder = "Optionnel (ghp_...)";
});

document.getElementById("addWebhookForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/webhooks", {
    method: "POST",
    body: JSON.stringify({
      name: document.getElementById("whNameInput").value,
      url: document.getElementById("whUrlInput").value,
      format: document.getElementById("whFormatInput").value,
    }),
  });
  document.getElementById("whNameInput").value = "";
  document.getElementById("whUrlInput").value = "";
  await loadOverview();
});

loadOverview();
