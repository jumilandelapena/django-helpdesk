/* Knowledge-base answer while the user types a new ticket.
 *
 * Watches the fields listed in #ai-kb-suggest[data-ai-fields], waits 800 ms
 * after the last keystroke, posts {title, body, queue} to data-ai-url and
 * shows the answer with links to the matching articles.
 */
(function () {
  "use strict";

  const box = document.getElementById("ai-kb-suggest");
  if (!box) {
    return;
  }
  const csrfToken = document.cookie.match(/csrftoken=([^;]+)/)?.[1] || "";
  const fields = box.dataset.aiFields.split(",").map((s) => document.querySelector(s.trim())).filter(Boolean);
  const queueField = document.querySelector(box.dataset.aiQueue || "");
  const answer = document.getElementById("ai-kb-answer");
  const links = document.getElementById("ai-kb-links");
  const resolve = document.getElementById("ai-kb-resolve");
  const spinner = document.getElementById("ai-kb-spinner");
  let timer = null;
  let lastQuery = "";

  function values() {
    const title = fields[0] ? fields[0].value : "";
    const body = fields[1] ? fields[1].value : "";
    const queue = queueField ? queueField.value : "";
    return { title, body, queue };
  }

  function render(data) {
    if (!data || !data.answer) {
      box.hidden = true;
      return;
    }
    answer.textContent = data.answer;
    links.innerHTML = "";
    (data.items || []).forEach((item) => {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = item.url;
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = item.title;
      li.appendChild(a);
      links.appendChild(li);
    });
    resolve.hidden = !data.can_resolve;
    box.hidden = false;
  }

  function ask() {
    const current = values();
    const query = (current.title + "\n" + current.body).trim();
    if (query.length < 20) {
      box.hidden = true;
      return;
    }
    if (query === lastQuery) {
      return;
    }
    lastQuery = query;
    spinner.hidden = false;
    box.hidden = false;
    fetch(box.dataset.aiUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify(current),
      credentials: "same-origin",
    })
      .then((r) => (r.ok ? r.json() : null))
      .then(render)
      .catch(() => {
        box.hidden = true;
      })
      .finally(() => {
        spinner.hidden = true;
      });
  }

  fields.forEach((field) => {
    field.addEventListener("input", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(ask, 800);
    });
  });
  if (queueField) {
    queueField.addEventListener("change", () => {
      lastQuery = "";
      ask();
    });
  }
  // Fields may be pre-filled from the URL (?title=...).
  ask();
})();
