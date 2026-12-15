// Requests to the loopback server that every conversation page shares.
// Rendering inlines this file as a classic script ahead of the page's module
// script, which calls these functions as globals.
/* exported postJson, fetchThreadText */

// Resolves to the response body; rejects with isRefused set when the server
// answered with an error status, and without it when the connection failed.
function postJson(path, payload) {
  return fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) })
    .then((response) => response.json().catch(() => ({})).then((body) => {
      if (response.ok) {
        return body;
      }
      const refusal = new Error(body.error || "HTTP " + response.status);
      refusal.isRefused = true;
      throw refusal;
    }));
}

// Resolves to the text of the message thread, or to null when the server
// answered with an error status: such a poll is skipped, and only a failed
// connection rejects, which means the server is gone.
function fetchThreadText() {
  return fetch("/thread").then((response) => (response.ok ? response.text() : null));
}
