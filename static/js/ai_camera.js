/* EduNexa AI Face Enrollment & Recognition Camera Helper */
(function () {
  let activeStream = null;

  async function startCamera(videoEl, statusEl) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (statusEl) statusEl.innerHTML = '<span class="text-danger">Webcam API unavailable in this browser. Use manual attendance fallback or image upload.</span>';
      return false;
    }
    try {
      activeStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } } });
      videoEl.srcObject = activeStream;
      await videoEl.play();
      if (statusEl) statusEl.innerHTML = '<span class="text-success"><i class="bi bi-camera-video-fill me-1"></i>Camera active. Look clearly at the frame.</span>';
      return true;
    } catch (err) {
      if (statusEl) statusEl.innerHTML = `<span class="text-warning"><i class="bi bi-exclamation-triangle-fill me-1"></i>Camera blocked or missing (${err.name}). Use upload or manual fallback below.</span>`;
      return false;
    }
  }

  function stopCamera(videoEl) {
    if (activeStream) {
      activeStream.getTracks().forEach((t) => t.stop());
      activeStream = null;
    }
    if (videoEl) videoEl.srcObject = null;
  }

  function grabFrame(videoEl) {
    const c = document.createElement("canvas");
    c.width = videoEl.videoWidth || 640;
    c.height = videoEl.videoHeight || 480;
    c.getContext("2d").drawImage(videoEl, 0, 0, c.width, c.height);
    return c.toDataURL("image/jpeg", 0.85);
  }

  window.EduAICamera = { startCamera, stopCamera, grabFrame };
})();
