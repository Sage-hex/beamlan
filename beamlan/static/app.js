(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  let state = null;
  let eventSource = null;
  let toastTimer = null;

  const isHost = () => state && state.role === "host";

  function showToast(msg, ms = 2600) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }

  function formatTime(ts) {
    try {
      return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch {
      return "";
    }
  }

  function kindLabel(kind) {
    return ({ video: "VID", image: "IMG", audio: "AUD", pdf: "PDF", text: "TXT" })[kind] || "FILE";
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, { credentials: "same-origin", ...opts });
    if (!res.ok) {
      let msg = `Request failed (${res.status})`;
      try {
        const body = await res.json();
        if (body.error) msg = body.error;
      } catch {}
      throw new Error(msg);
    }
    return res.json();
  }

  function render() {
    if (!state) return;

    if (state.role === "guest_locked") {
      $("app-shell").classList.add("hidden");
      $("pin-view").classList.remove("hidden");
      $("pin-host-name").textContent = state.host_name || "Desktop";
      return;
    }

    $("pin-view").classList.add("hidden");
    $("app-shell").classList.remove("hidden");

    const hostMode = isHost();
    document.querySelectorAll(".host-only").forEach((el) => el.classList.toggle("hidden", !hostMode));
    document.querySelectorAll(".guest-only").forEach((el) => el.classList.toggle("hidden", hostMode));
    document.querySelector(".grid").classList.toggle("guest-layout", !hostMode);

    $("role-label").textContent = hostMode
      ? `Host • ${state.host_name || "This PC"}`
      : `Connected to ${state.host_name || "Desktop"}`;

    if (hostMode) {
      $("upload-title").textContent = "Send Files to Phone / Devices";
      $("upload-subtitle").textContent = "Drag & drop, browse, or pick directly without copying";
      $("drop-main-text").textContent = "Drop files here to share over Wi-Fi";
      $("files-heading").textContent = "Shared & Received Files";
      $("share-url").value = state.share_url;
      $("qr-img").src = `/api/qr.svg?v=${encodeURIComponent(state.share_url)}`;
      $("pin-status-pill").textContent = state.pin_required ? "PIN Locked" : "Open Link";
      $("btn-pin-toggle").textContent = state.pin_required ? "Edit PIN" : "Set PIN";
      $("stat-sent").textContent = state.bytes_sent_human || "0 B";
      $("stat-recv").textContent = state.bytes_received_human || "0 B";
      $("stat-disk").textContent = state.disk_free_human || "—";
      $("receive-path-label").textContent = state.receive_dir || "";

      const sel = $("iface-select");
      const current = state.selected_ip;
      const ifaces = state.interfaces || [];
      sel.innerHTML = ifaces
        .map((i) => `<option value="${escapeHtml(i.ip)}"${i.ip === current ? " selected" : ""}>${escapeHtml(i.ip)} — ${escapeHtml(i.label)}</option>`)
        .join("");

      const eventsEl = $("events-list");
      eventsEl.innerHTML = (state.events || [])
        .map((ev) => `<li class="event-item"><span>${escapeHtml(ev.message)}</span><span class="event-time">${formatTime(ev.time)}</span></li>`)
        .join("");
    } else {
      $("upload-title").textContent = `Send Files to ${state.host_name || "Host"}`;
      $("upload-subtitle").textContent = state.allow_uploads
        ? "Photos, videos, or any file from this device"
        : "Uploads disabled by host";
      $("drop-card").classList.toggle("hidden", !state.allow_uploads);
      $("files-heading").textContent = "Files Ready to Download";
    }

    const files = state.files || [];
    $("files-count").textContent = `${files.length} file${files.length === 1 ? "" : "s"}`;
    $("files-empty").classList.toggle("hidden", files.length > 0);
    const listEl = $("files-list");
    listEl.innerHTML = "";

    for (const f of files) {
      const row = document.createElement("div");
      row.className = "file-row";
      const canPreview = f.kind === "video" || f.kind === "image" || f.kind === "audio";
      const dlUrl = `/api/files/${encodeURIComponent(f.id)}/download`;
      const prevUrl = `/api/files/${encodeURIComponent(f.id)}/preview`;
      const dirTag = f.direction === "inbound"
        ? `<span class="tag-in">Received</span>`
        : `<span class="tag-out">Shared</span>`;

      row.innerHTML = `
        <div class="file-badge ${escapeHtml(f.kind)}">${kindLabel(f.kind)}</div>
        <div class="file-info">
          <div class="file-name" title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</div>
          <div class="file-meta">
            <span>${escapeHtml(f.size_human)}</span>
            ${dirTag}
            ${f.downloads > 0 ? `<span>• ${f.downloads} download${f.downloads === 1 ? "" : "s"}</span>` : ""}
          </div>
        </div>
        <div class="file-actions">
          ${canPreview ? `<button class="btn btn-secondary btn-sm" data-action="preview" type="button">Preview</button>` : ""}
          <a class="btn btn-primary btn-sm" href="${dlUrl}" download>Download</a>
          ${hostMode ? `<button class="btn btn-danger-ghost btn-sm" data-action="remove" type="button">Remove</button>` : ""}
        </div>
      `;

      const prevBtn = row.querySelector('[data-action="preview"]');
      if (prevBtn) {
        prevBtn.addEventListener("click", () => openPreview(f, prevUrl, dlUrl));
      }
      const remBtn = row.querySelector('[data-action="remove"]');
      if (remBtn) {
        remBtn.addEventListener("click", async () => {
          try {
            await api(`/api/files/${encodeURIComponent(f.id)}`, { method: "DELETE" });
            showToast(`Removed ${f.name}`);
            await refresh();
          } catch (err) {
            showToast(err.message);
          }
        });
      }
      listEl.appendChild(row);
    }
  }

  function openPreview(file, prevUrl, dlUrl) {
    $("preview-title").textContent = file.name;
    $("preview-download").href = dlUrl;
    const body = $("preview-body");
    body.innerHTML = "";
    if (file.kind === "video") {
      const v = document.createElement("video");
      v.src = prevUrl;
      v.controls = true;
      v.playsInline = true;
      v.autoplay = true;
      body.appendChild(v);
    } else if (file.kind === "image") {
      const img = document.createElement("img");
      img.src = prevUrl;
      img.alt = file.name;
      body.appendChild(img);
    } else if (file.kind === "audio") {
      const a = document.createElement("audio");
      a.src = prevUrl;
      a.controls = true;
      a.autoplay = true;
      body.appendChild(a);
    }
    $("preview-modal").classList.remove("hidden");
  }

  function closePreview() {
    $("preview-body").innerHTML = "";
    $("preview-modal").classList.add("hidden");
  }

  async function refresh() {
    try {
      state = await api("/api/state");
      render();
      if (state.role !== "guest_locked" && !eventSource) {
        connectEvents();
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  function connectEvents() {
    if (eventSource) eventSource.close();
    eventSource = new EventSource("/api/events");
    eventSource.onmessage = () => {
      refresh();
    };
    eventSource.onerror = () => {
      // EventSource automatically reconnects
    };
  }

  function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const formData = new FormData();
    files.forEach((f) => formData.append("files", f, f.name));

    const wrap = $("upload-progress-wrap");
    const bar = $("upload-progress-bar");
    const pct = $("upload-progress-pct");
    const label = $("upload-progress-label");
    wrap.classList.remove("hidden");
    bar.style.width = "0%";
    pct.textContent = "0%";
    label.textContent = files.length === 1 ? `Sending ${files[0].name}…` : `Sending ${files.length} files…`;

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.upload.addEventListener("progress", (ev) => {
      if (ev.lengthComputable) {
        const p = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
        bar.style.width = `${p}%`;
        pct.textContent = `${p}%`;
      }
    });
    xhr.addEventListener("load", () => {
      wrap.classList.add("hidden");
      if (xhr.status >= 200 && xhr.status < 300) {
        showToast(files.length === 1 ? `Sent ${files[0].name}` : `Sent ${files.length} files`);
        refresh();
      } else {
        let msg = `Upload failed (${xhr.status})`;
        try {
          msg = JSON.parse(xhr.responseText).error || msg;
        } catch {}
        showToast(msg, 4000);
      }
    });
    xhr.addEventListener("error", () => {
      wrap.classList.add("hidden");
      showToast("Network error during upload.", 4000);
    });
    xhr.send(formData);
  }

  // Event wiring
  const dz = $("dropzone");
  const fileInput = $("file-input");
  dz.addEventListener("click", () => fileInput.click());
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => {
    uploadFiles(fileInput.files);
    fileInput.value = "";
  });
  ["dragenter", "dragover"].forEach((evt) =>
    dz.addEventListener(evt, (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((evt) =>
    dz.addEventListener(evt, (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
    })
  );
  dz.addEventListener("drop", (e) => uploadFiles(e.dataTransfer.files));

  $("btn-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("share-url").value);
      showToast("Share link copied!");
    } catch {
      $("share-url").select();
      document.execCommand("copy");
      showToast("Share link copied!");
    }
  });

  $("iface-select").addEventListener("change", async (e) => {
    try {
      await api("/api/host/interface", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ip: e.target.value }),
      });
      await refresh();
      showToast("Updated QR code for new network interface");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-rotate").addEventListener("click", async () => {
    try {
      await api("/api/host/rotate", { method: "POST" });
      await refresh();
      showToast("New QR link generated");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-native-pick").addEventListener("click", async () => {
    try {
      const res = await api("/api/host/pick-files", { method: "POST" });
      if (res.added && res.added.length) {
        showToast(`Added ${res.added.length} file${res.added.length === 1 ? "" : "s"}`);
      } else {
        showToast("Tip: drag & drop files above if picker isn't available.");
      }
      await refresh();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-open-folder").addEventListener("click", async () => {
    try {
      await api("/api/host/open-received", { method: "POST" });
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-stop").addEventListener("click", async () => {
    if (!confirm("Stop BeamLAN server and end all active Wi-Fi connections?")) return;
    try {
      await api("/api/host/shutdown", { method: "POST" });
      if (eventSource) eventSource.close();
      showToast("BeamLAN stopped. You can close this tab.", 6000);
    } catch (err) {
      showToast(err.message);
    }
  });

  // PIN unlock (guest)
  $("pin-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("pin-error");
    errEl.classList.add("hidden");
    try {
      await api("/api/auth/pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: $("pin-input").value }),
      });
      $("pin-input").value = "";
      await refresh();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  // PIN config (host)
  $("btn-pin-toggle").addEventListener("click", () => $("pin-config-modal").classList.remove("hidden"));
  $("pin-config-close").addEventListener("click", () => $("pin-config-modal").classList.add("hidden"));
  $("pin-config-bg").addEventListener("click", () => $("pin-config-modal").classList.add("hidden"));
  $("pin-config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/host/pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: $("pin-config-input").value }),
      });
      $("pin-config-modal").classList.add("hidden");
      showToast("PIN updated");
      await refresh();
    } catch (err) {
      showToast(err.message, 3500);
    }
  });
  $("btn-pin-clear").addEventListener("click", async () => {
    try {
      await api("/api/host/pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: "" }),
      });
      $("pin-config-input").value = "";
      $("pin-config-modal").classList.add("hidden");
      showToast("PIN disabled");
      await refresh();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Preview close
  $("preview-close").addEventListener("click", closePreview);
  $("preview-close-bg").addEventListener("click", closePreview);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closePreview();
      $("pin-config-modal").classList.add("hidden");
    }
  });

  // Register offline-ready PWA service worker
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  refresh();
})();
