(function () {
  "use strict";
  const form = document.getElementById("auth-form");
  const errBox = document.getElementById("auth-error");
  const submitBtn = document.getElementById("auth-submit");
  const needsSetup = document.body.dataset.needsSetup === "1";

  function showErr(msg) {
    errBox.textContent = msg;
    errBox.classList.remove("hidden");
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    errBox.classList.add("hidden");
    const username = document.getElementById("username").value.trim();
    const password = document.getElementById("password").value;
    if (needsSetup) {
      const confirm = document.getElementById("password-confirm").value;
      if (password !== confirm) {
        showErr("Passwords do not match.");
        return;
      }
      if (password.length < 8) {
        showErr("Password must be at least 8 characters long.");
        return;
      }
    }
    submitBtn.disabled = true;
    try {
      const res = await fetch(needsSetup ? "/api/v1/auth/setup" : "/api/v1/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ username, password })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showErr(data.detail || `Authentication failed (HTTP ${res.status}).`);
        return;
      }
      window.location.replace("/");
    } catch (err) {
      showErr("Unable to reach RepoFlux server: " + err.message);
    } finally {
      submitBtn.disabled = false;
    }
  });
})();
