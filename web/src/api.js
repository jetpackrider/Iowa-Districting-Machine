async function json(res) {
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.error || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

export const getHealth = () => fetch("/api/health").then(json);
export const listRuns = () => fetch("/api/runs").then(json);
export const getRun = (id) => fetch(`/api/runs/${id}`).then(json);
export const cancelRun = (id) => fetch(`/api/runs/${id}/cancel`, { method: "POST" }).then(json);
export const deleteRun = (id) => fetch(`/api/runs/${id}`, { method: "DELETE" }).then(json);

export const startRun = (params) =>
  fetch("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  }).then(json);

const post = (url, body) =>
  fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then(json);

/** Redraw one county inside a finished seed, leaving the rest of its map. */
export const resplitCounty = (id, body) => post(`/api/runs/${id}/resplit`, body);

/** Step back and forward through the versions a seed has collected. */
export const undoResplit = (id, seed) => post(`/api/runs/${id}/undo`, { seed });
export const redoResplit = (id, seed) => post(`/api/runs/${id}/redo`, { seed });
