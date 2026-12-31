/* EduNexa Dynamic QR Code Payment Modal Controller
 * Strictly relies on server-side status polling & gateway verification (never trusts client scan).
 */
(function () {
  let activePaymentRef = null;
  let activeOptions = null;
  let pollTimer = null;
  let countdownTimer = null;
  let modalInstance = null;

  function csrfToken() {
    const m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute("content") : "";
  }

  function makeIdempotencyKey() {
    return "en_" + Date.now() + "_" + Math.random().toString(36).slice(2, 10);
  }

  function stopTimers() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
  }

  function setStatusBadge(status) {
    const el = document.getElementById("qrPayStatusBadge");
    if (!el) return;
    el.className = "badge rounded-pill px-3 py-2 ";
    if (status === "SUCCESS") {
      el.className += "bg-success";
      el.innerHTML = '<i class="bi bi-check-circle-fill me-1"></i>SUCCESS';
    } else if (status === "FAILED") {
      el.className += "bg-danger";
      el.innerHTML = '<i class="bi bi-x-circle-fill me-1"></i>FAILED';
    } else {
      el.className += "bg-warning text-dark";
      el.innerHTML = '<span class="spinner-border spinner-border-sm me-1" style="width:.75rem;height:.75rem;"></span>PENDING';
    }
  }

  function startCountdown(expiresAt) {
    if (countdownTimer) clearInterval(countdownTimer);
    const el = document.getElementById("qrPayCountdown");
    if (!el || !expiresAt) { if (el) el.textContent = ""; return; }
    const target = new Date(expiresAt.replace(" ", "T")).getTime();
    function tick() {
      const diff = Math.max(0, Math.floor((target - Date.now()) / 1000));
      const m = String(Math.floor(diff / 60)).padStart(2, "0");
      const s = String(diff % 60).padStart(2, "0");
      el.innerHTML = `<i class="bi bi-clock me-1"></i>${diff > 0 ? m + ":" + s : "Expired"}`;
      if (diff <= 0) clearInterval(countdownTimer);
    }
    tick();
    countdownTimer = setInterval(tick, 1000);
  }

  function renderState(data) {
    activePaymentRef = data.payment_ref;
    document.getElementById("qrPayLoading").classList.add("d-none");
    document.getElementById("qrPayError").classList.add("d-none");
    document.getElementById("qrPayBody").classList.remove("d-none");

    document.getElementById("qrPayBranchLabel").textContent = (data.branch_name || "EduNexa") + (data.branch_code ? " (" + data.branch_code + ")" : "");
    document.getElementById("qrPayAmount").textContent = "₹" + Number(data.amount || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    document.getElementById("qrPayDesc").textContent = data.description || "Fee Payment";
    document.getElementById("qrPayRef").textContent = data.payment_ref || "-";
    document.getElementById("qrPayTxnRef").textContent = data.txn_ref || "-";
    setStatusBadge(data.status);

    const qrImg = document.getElementById("qrPayImg");
    if (data.qr_url && data.status === "PENDING") {
      qrImg.src = data.qr_url + "?t=" + Date.now();
    }

    if (data.upi_links) {
      document.getElementById("upiLinkGpay").href = data.upi_links.gpay || "#";
      document.getElementById("upiLinkPhonepe").href = data.upi_links.phonepe || "#";
      document.getElementById("upiLinkPaytm").href = data.upi_links.paytm || "#";
      document.getElementById("upiLinkAny").href = data.upi_links.upi || "#";
    }

    const notice = document.getElementById("qrGatewayNotice");
    if (data.status === "PENDING") {
      if (data.verification_message) {
        notice.innerHTML = `<i class="bi bi-info-circle-fill me-1"></i>${data.verification_message}`;
      } else if (!data.live_verification_ready) {
        notice.innerHTML = '<i class="bi bi-shield-exclamation me-1"></i><strong>Gateway setup pending:</strong> Configure <code>RAZORPAY_*</code> or <code>PAYMENT_WEBHOOK_SECRET</code> (plus UPI VPA) on the server for live automatic capture. Status remains <strong>PENDING</strong> until verified by webhook/API.';
      } else if (!data.merchant_vpa_configured && data.gateway_provider === "upi_webhook") {
        notice.innerHTML = '<i class="bi bi-exclamation-triangle-fill me-1"></i>Configure <code>UPI_MERCHANT_VPA</code> in Admin Settings / <code>.env</code> so UPI apps route to your real bank account. Status updates only via verified server webhook.';
      }
      notice.classList.remove("d-none");
      document.getElementById("qrImageWrap").classList.remove("d-none");
      document.getElementById("qrUpiApps").classList.remove("d-none");
      document.getElementById("qrSuccessActions").classList.add("d-none");
      document.getElementById("qrFailedActions").classList.add("d-none");
      document.getElementById("qrVerifyNowBtn").classList.remove("d-none");
      startCountdown(data.expires_at);
    } else if (data.status === "SUCCESS") {
      stopTimers();
      document.getElementById("qrImageWrap").classList.add("d-none");
      document.getElementById("qrUpiApps").classList.add("d-none");
      document.getElementById("qrGatewayNotice").classList.add("d-none");
      document.getElementById("qrFailedActions").classList.add("d-none");
      document.getElementById("qrVerifyNowBtn").classList.add("d-none");
      document.getElementById("qrPayCountdown").textContent = "Verified";

      if (data.utr_number || data.gateway_payment_id) {
        document.getElementById("qrPayUtrRow").classList.remove("d-none");
        document.getElementById("qrPayUtr").textContent = data.utr_number || data.gateway_payment_id;
      }
      if (data.receipt) {
        document.getElementById("qrReceiptNo").textContent = data.receipt.receipt_no;
        document.getElementById("qrReceiptViewBtn").href = data.receipt.view_url;
        document.getElementById("qrReceiptPdfBtn").href = data.receipt.pdf_url;
      }
      document.getElementById("qrSuccessActions").classList.remove("d-none");
    } else if (data.status === "FAILED") {
      stopTimers();
      document.getElementById("qrImageWrap").classList.add("d-none");
      document.getElementById("qrUpiApps").classList.add("d-none");
      document.getElementById("qrGatewayNotice").classList.add("d-none");
      document.getElementById("qrSuccessActions").classList.add("d-none");
      document.getElementById("qrVerifyNowBtn").classList.add("d-none");
      document.getElementById("qrFailedReason").textContent = data.failure_reason || "Payment failed or expired before gateway confirmation.";
      document.getElementById("qrFailedActions").classList.remove("d-none");
      document.getElementById("qrPayCountdown").textContent = "Closed";
    }
  }

  async function pollStatus() {
    if (!activePaymentRef) return;
    try {
      const resp = await fetch(`/payments/api/status/${encodeURIComponent(activePaymentRef)}`, { cache: "no-store" });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data.ok) renderState(data);
    } catch (_) {}
  }

  window.openQrPaymentModal = async function (opts) {
    activeOptions = opts || {};
    stopTimers();
    const modalEl = document.getElementById("enQrPayModal");
    if (!modalEl) return;
    if (!modalInstance) {
      modalInstance = new bootstrap.Modal(modalEl);
      modalEl.addEventListener("hidden.bs.modal", () => {
        stopTimers();
        if (activeOptions && activeOptions.reloadOnClose) {
          window.location.reload();
        }
      });
    }
    const retryBtn = document.getElementById("qrRetryBtn");
    if (retryBtn) {
      retryBtn.onclick = () => window.openQrPaymentModal({ ...activeOptions, forceNewKey: true });
    }

    document.getElementById("qrPayLoading").classList.remove("d-none");
    document.getElementById("qrPayError").classList.add("d-none");
    document.getElementById("qrPayBody").classList.add("d-none");
    document.getElementById("qrVerifyNowBtn").classList.add("d-none");
    modalInstance.show();

    const idemKey = (!opts.forceNewKey && opts.idempotencyKey) ? opts.idempotencyKey : makeIdempotencyKey();
    activeOptions.idempotencyKey = idemKey;

    try {
      const resp = await fetch("/payments/api/initiate", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken(),
          "Idempotency-Key": idemKey,
        },
        body: JSON.stringify({
          fee_head_id: opts.feeHeadId || null,
          branch_id: opts.branchId || null,
          amount: opts.amount || 0,
          description: opts.description || "",
          idempotency_key: idemKey,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        document.getElementById("qrPayLoading").classList.add("d-none");
        document.getElementById("qrPayErrorMsg").textContent = data.error || "Unable to create payment order.";
        document.getElementById("qrPayError").classList.remove("d-none");
        return;
      }
      renderState(data);
      if (data.status === "PENDING") {
        pollTimer = setInterval(pollStatus, 3000);
      }
    } catch (err) {
      document.getElementById("qrPayLoading").classList.add("d-none");
      document.getElementById("qrPayErrorMsg").textContent = "Network error while contacting payment server.";
      document.getElementById("qrPayError").classList.remove("d-none");
    }
  };

  window.verifyActiveQrPayment = async function () {
    if (!activePaymentRef) return;
    const btn = document.getElementById("qrVerifyNowBtn");
    if (btn) btn.disabled = true;
    try {
      const resp = await fetch(`/payments/api/verify/${encodeURIComponent(activePaymentRef)}`, {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken() },
      });
      const data = await resp.json();
      if (data.ok) renderState(data);
    } catch (_) {}
    if (btn) btn.disabled = false;
  };
})();
