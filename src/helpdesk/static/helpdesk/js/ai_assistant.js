/* AI assistant buttons on the ticket page.
 *
 * Any element with data-ai-url and data-ai-action posts JSON to that URL
 * (CSRF token from the cookie, same as the kanban board) and then:
 *   reload      - reloads the page so server-rendered state is fresh
 *   summary     - writes data.summary into [data-ai-target]
 *   reply-draft - puts data.draft into the respond textarea (#commentBox)
 * Errors go into the nearest .ai-error inside [data-ai-panel].
 */
(function () {
  "use strict";

  const csrfToken = document.cookie.match(/csrftoken=([^;]+)/)?.[1] || "";

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify(body || {}),
      credentials: "same-origin",
    }).then((response) =>
      response
        .json()
        .catch(() => ({}))
        .then((data) => ({ ok: response.ok && data.ok !== false, status: response.status, data }))
    );
  }

  function showError(button, message) {
    const panel = button.closest("[data-ai-panel]") || document;
    const box = panel.querySelector(".ai-error");
    if (box) {
      box.textContent = message;
      box.hidden = false;
    } else {
      window.alert(message);
    }
  }

  function setBusy(button, busy) {
    button.disabled = busy;
    if (busy) {
      button.dataset.aiLabel = button.innerHTML;
      button.innerHTML = '<i class="fa-solid fa-spinner fa-spin me-1"></i>' + (button.dataset.aiBusy || "Working…");
    } else if (button.dataset.aiLabel) {
      button.innerHTML = button.dataset.aiLabel;
    }
  }

  function payloadFor(button) {
    const body = {};
    const input = button.dataset.aiInput ? document.querySelector(button.dataset.aiInput) : null;
    if (input) {
      body.instructions = input.value;
    }
    if (button.dataset.aiLanguage) {
      body.language = button.dataset.aiLanguage;
    }
    return body;
  }

  function handle(button, result) {
    const action = button.dataset.aiAction;
    const data = result.data || {};
    if (!result.ok) {
      showError(button, data.error || "The AI request failed (" + result.status + ").");
      return;
    }
    if (action === "reload") {
      window.location.reload();
    } else if (action === "summary") {
      const target = document.querySelector(button.dataset.aiTarget || "#ai-summary-text");
      if (target) {
        target.textContent = data.summary || "";
      }
      const details = document.querySelector("#ai-summary-details");
      if (details) {
        const questions = (data.summary_details && data.summary_details.open_questions) || [];
        const next = (data.summary_details && data.summary_details.next_action) || "";
        details.innerHTML = "";
        if (questions.length) {
          const ul = document.createElement("ul");
          ul.className = "mb-1 small";
          questions.forEach((q) => {
            const li = document.createElement("li");
            li.textContent = q;
            ul.appendChild(li);
          });
          details.appendChild(ul);
        }
        if (next) {
          const p = document.createElement("p");
          p.className = "mb-0 small";
          p.innerHTML = "<strong>Next: </strong>";
          p.appendChild(document.createTextNode(next));
          details.appendChild(p);
        }
      }
      const stale = document.querySelector("#ai-summary-stale");
      if (stale) {
        stale.hidden = true;
      }
    } else if (action === "reply-draft") {
      const box = document.querySelector("#commentBox");
      if (!box) {
        showError(button, "Open the Respond form first.");
        return;
      }
      if (box.value.trim() && !window.confirm("Replace the text in the reply box with the AI draft?")) {
        return;
      }
      box.value = data.draft || "";
      const tab = document.querySelector("#respond-tab");
      if (tab && window.bootstrap) {
        window.bootstrap.Tab.getOrCreateInstance(tab).show();
      }
      box.focus();
    }
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest("[data-ai-action][data-ai-url]");
    if (!button) {
      return;
    }
    event.preventDefault();
    const panel = button.closest("[data-ai-panel]");
    const box = panel ? panel.querySelector(".ai-error") : null;
    if (box) {
      box.hidden = true;
    }
    setBusy(button, true);
    post(button.dataset.aiUrl, payloadFor(button))
      .then((result) => handle(button, result))
      .catch(() => showError(button, "The AI request failed."))
      .finally(() => setBusy(button, false));
  });

  window.helpdeskAI = { post: post };
})();
