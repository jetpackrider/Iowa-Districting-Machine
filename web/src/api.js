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
