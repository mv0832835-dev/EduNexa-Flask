/* EduNexa Chart.js Dashboard Analytics */
(function () {
  let instances = [];

  function palette() {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    return {
      text: isDark ? "#cbd5e1" : "#475569",
      grid: isDark ? "rgba(148,163,184,0.12)" : "rgba(15,23,42,0.06)",
      royal: "#1d4ed8",
      sky: "#3b82f6",
      navy: "#0b1f44",
      emerald: "#10b981",
      amber: "#f59e0b",
    };
  }

  function destroyCharts() {
    instances.forEach((c) => { try { c.destroy(); } catch {} });
    instances = [];
  }

  async function loadCharts() {
    const trendCanvas = document.getElementById("chartAttendanceTrend");
    const deptCanvas = document.getElementById("chartDeptComparison");
    const perfCanvas = document.getElementById("chartPerformance");
    const studentCanvas = document.getElementById("chartStudentSubjects");
    const branchPayCanvas = document.getElementById("chartBranchCollections");
    const payStatusCanvas = document.getElementById("chartPaymentStatus");
    if (!trendCanvas && !deptCanvas && !perfCanvas && !studentCanvas && !branchPayCanvas && !payStatusCanvas) return;
    if (typeof Chart === "undefined") return;

    destroyCharts();
    const statsEl = document.getElementById("dashboardPaymentStats");
    const bid = statsEl ? statsEl.getAttribute("data-branch-id") : "";
    const resp = await fetch(bid ? `/api/analytics/overview?branch_id=${encodeURIComponent(bid)}` : "/api/analytics/overview");
    if (!resp.ok) return;
    const data = await resp.json();
    const p = palette();

    if (data.student_mode) {
      if (studentCanvas) {
        instances.push(new Chart(studentCanvas, {
          type: "bar",
          data: {
            labels: data.subject_labels || [],
            datasets: [
              { label: "Attendance %", data: data.subject_pct || [], backgroundColor: "rgba(29, 78, 216, 0.82)", borderRadius: 8 },
              { label: "Marks %", data: data.marks_pct || [], backgroundColor: "rgba(16, 185, 129, 0.78)", borderRadius: 8 },
            ],
          },
          options: {
            responsive: true, maintainAspectRatio: false,
            scales: {
              y: { beginAtZero: true, max: 100, ticks: { color: p.text }, grid: { color: p.grid } },
              x: { ticks: { color: p.text }, grid: { display: false } },
            },
            plugins: { legend: { labels: { color: p.text } } },
          },
        }));
      }
      return;
    }

    if (trendCanvas && data.trend) {
      instances.push(new Chart(trendCanvas, {
        type: "line",
        data: {
          labels: data.trend.labels,
          datasets: [{
            label: "Attendance %",
            data: data.trend.percentages,
            borderColor: p.royal,
            backgroundColor: "rgba(29, 78, 216, 0.12)",
            fill: true, tension: 0.36, borderWidth: 3, pointRadius: 4, pointBackgroundColor: "#fff", pointBorderColor: p.royal, pointBorderWidth: 2,
          }],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          scales: {
            y: { min: 40, max: 100, ticks: { color: p.text, callback: (v) => v + "%" }, grid: { color: p.grid } },
            x: { ticks: { color: p.text }, grid: { display: false } },
          },
          plugins: { legend: { labels: { color: p.text } } },
        },
      }));
    }

    if (deptCanvas && data.dept_att) {
      instances.push(new Chart(deptCanvas, {
        type: "bar",
        data: {
          labels: data.dept_att.labels,
          datasets: [{
            label: "Attendance %",
            data: data.dept_att.percentages,
            backgroundColor: ["#0b1f44", "#1d4ed8", "#2563eb", "#3b82f6", "#60a5fa"],
            borderRadius: 8,
          }],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          scales: {
            y: { beginAtZero: true, max: 100, ticks: { color: p.text }, grid: { color: p.grid } },
            x: { ticks: { color: p.text }, grid: { display: false } },
          },
          plugins: { legend: { display: false } },
        },
      }));
    }

    if (perfCanvas && data.dept_perf) {
      instances.push(new Chart(perfCanvas, {
        type: "doughnut",
        data: {
          labels: data.dept_perf.labels,
          datasets: [{
            data: data.dept_perf.avg_pct,
            backgroundColor: ["#0b1f44", "#1d4ed8", "#3b82f6", "#10b981", "#f59e0b"],
            borderWidth: 2, borderColor: "transparent",
          }],
        },
        options: {
          responsive: true, maintainAspectRatio: false, cutout: "66%",
          plugins: { legend: { position: "bottom", labels: { color: p.text, boxWidth: 12, padding: 12 } } },
        },
      }));
    }

    if (branchPayCanvas && data.branch_collections && (data.branch_collections.labels || []).length) {
      instances.push(new Chart(branchPayCanvas, {
        type: "bar",
        data: {
          labels: data.branch_collections.labels,
          datasets: [
            { label: "Total Collected (₹)", data: data.branch_collections.collected, backgroundColor: "rgba(16, 185, 129, 0.85)", borderRadius: 8 },
            { label: "Today (₹)", data: data.branch_collections.today, backgroundColor: "rgba(29, 78, 216, 0.85)", borderRadius: 8 },
          ],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          scales: {
            y: { beginAtZero: true, ticks: { color: p.text, callback: (v) => "₹" + Number(v).toLocaleString("en-IN") }, grid: { color: p.grid } },
            x: { ticks: { color: p.text }, grid: { display: false } },
          },
          plugins: { legend: { labels: { color: p.text } } },
        },
      }));
    }

    if (payStatusCanvas && data.payment_status) {
      instances.push(new Chart(payStatusCanvas, {
        type: "doughnut",
        data: {
          labels: data.payment_status.labels,
          datasets: [{
            data: data.payment_status.counts,
            backgroundColor: ["#10b981", "#f59e0b", "#ef4444"],
            borderWidth: 2, borderColor: "transparent",
          }],
        },
        options: {
          responsive: true, maintainAspectRatio: false, cutout: "66%",
          plugins: { legend: { position: "bottom", labels: { color: p.text, boxWidth: 12, padding: 12 } } },
        },
      }));
    }
  }

  window.refreshEduNexaCharts = loadCharts;
  document.addEventListener("DOMContentLoaded", loadCharts);
})();
