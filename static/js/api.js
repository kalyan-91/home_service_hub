/*
 * Small fetch helpers used by the pages' scripts.
 * Every helper returns the parsed JSON, or throws an Error whose message
 * is the server's "error" text (or "HTTP <status>").
 */
async function apiRequest(path, options) {
  const opts = Object.assign(
    { credentials: "same-origin", headers: { "Accept": "application/json" } },
    options || {}
  );

  const res = await fetch(path, opts);

  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null; // empty or non-JSON response
  }

  if (!res.ok) {
    const message = (data && (data.error || data.message)) || ("HTTP " + res.status);
    const err = new Error(message);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function apiGet(path) {
  return apiRequest(path, { method: "GET" });
}

function apiSend(method, path, body) {
  return apiRequest(path, {
    method: method,
    headers: { "Accept": "application/json", "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
}

function apiPost(path, body)   { return apiSend("POST", path, body); }
function apiPut(path, body)    { return apiSend("PUT", path, body); }
function apiPatch(path, body)  { return apiSend("PATCH", path, body); }
function apiDelete(path)       { return apiSend("DELETE", path); }
