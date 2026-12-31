/* EduNexa Global UI JS — Theme, Sidebar, CSRF Helper, Notifications & Offline Attendance Queue */
(function () {
  // 1. Theme (light / dark) persistence
  const root = document.documentElement;
  const savedTheme = localStorage.getItem("edunexa-theme") || "light";
  root.setAttribute("data-theme", savedTheme);

  function updateThemeIcon() {
    const icon = document.getElementById("themeToggleIcon");
    if (!icon) return;
    icon.className = root.getAttribute("data-theme") === "dark" ? "bi bi-sun-fill" : "bi bi-moon-stars-fill";
  }

  window.toggleTheme = function () {
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    localStorage.setItem("edunexa-theme", next);
    updateThemeIcon();
    if (window.refreshEduNexaCharts) window.refreshEduNexaCharts();
  };

  // 2. Sidebar drawer on mobile
  window.toggleSidebar = function () {
    const sb = document.getElementById("enSidebar");
    const bd = document.getElementById("enSidebarBackdrop");
    if (sb) sb.classList.toggle("open");
    if (bd) bd.classList.toggle("show");
  };

  // 3. CSRF helper for JSON fetch calls
  window.getCsrfToken = function () {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  };

  window.enPostJson = async function (url, payload) {
    const resp = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": window.getCsrfToken(),
      },
      body: JSON.stringify(Object.assign({}, payload || {}, { csrf_token: window.getCsrfToken() })),
    });
    const data = await resp.json().catch(() => ({ ok: false, error: "Unexpected server response." }));
    return { status: resp.status, ok: resp.ok && data.ok !== false, data };
  };

  // 4. Mark all notifications read
  window.markAllNotificationsRead = async function () {
    await window.enPostJson("/notices/api/notifications/read-all", {});
    const dot = document.getElementById("notifBadgeDot");
    if (dot) dot.remove();
    document.querySelectorAll(".en-notif-unread").forEach((el) => el.classList.remove("en-notif-unread", "fw-semibold"));
  };

  // 5. Offline Attendance Queue (localStorage buffer + safe sync)
  const QUEUE_KEY = "edunexa_offline_attendance_queue";
  window.EduOfflineQueue = {
    list() {
      try { return JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]"); }
      catch { return []; }
    },
    enqueue(entry) {
      const q = this.list();
      entry.client_sync_id = entry.client_sync_id || ("off_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8));
      q.push(entry);
      localStorage.setItem(QUEUE_KEY, JSON.stringify(q));
      this.renderCount();
      return entry;
    },
    clear() {
      localStorage.removeItem(QUEUE_KEY);
      this.renderCount();
    },
    renderCount() {
      const n = this.list().length;
      document.querySelectorAll("[data-offline-queue-count]").forEach((el) => { el.textContent = String(n); });
      document.querySelectorAll("[data-offline-sync-btn]").forEach((btn) => { btn.disabled = n === 0; });
    },
    async syncNow() {
      const entries = this.list();
      if (!entries.length) return { ok: true, synced: 0 };
      const res = await window.enPostJson("/attendance/api/offline-sync", { entries });
      if (res.ok) {
        this.clear();
        window.showToast(`Offline sync complete: ${res.data.synced} synced, ${res.data.duplicates} duplicates skipped.`, "success");
      } else {
        window.showToast("Offline sync failed. Entries remain safely buffered.", "danger");
      }
      return res;
    },
  };

  // 6. Toast helper
  window.showToast = function (msg, level = "primary") {
    let wrap = document.getElementById("enToastContainer");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "enToastContainer";
      wrap.className = "position-fixed bottom-0 end-0 p-3";
      wrap.style.zIndex = "2050";
      document.body.appendChild(wrap);
    }
    const el = document.createElement("div");
    el.className = `toast align-items-center text-bg-${level} border-0 show mb-2`;
    el.setAttribute("role", "alert");
    el.innerHTML = `<div class="d-flex"><div class="toast-body">${msg}</div><button type="button" class="btn-close btn-close-white me-2 m-auto" onclick="this.closest('.toast').remove()"></button></div>`;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 4500);
  };

  // 7. Page loader dismissal & init
  document.addEventListener("DOMContentLoaded", function () {
    updateThemeIcon();
    window.EduOfflineQueue.renderCount();
    const loader = document.getElementById("enLoader");
    if (loader) {
      setTimeout(() => loader.classList.add("hidden"), 120);
    }
    // Auto-fade flash alerts after 6 seconds
    document.querySelectorAll(".alert.auto-dismiss").forEach((al) => {
      setTimeout(() => { al.classList.remove("show"); setTimeout(() => al.remove(), 250); }, 6000);
    });
    // Sync when coming back online
    window.addEventListener("online", () => {
      if (window.EduOfflineQueue.list().length > 0) {
        window.EduOfflineQueue.syncNow();
      }
    });
  });
})();
