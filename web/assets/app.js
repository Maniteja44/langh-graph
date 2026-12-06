const $ = (selector) => document.querySelector(selector);
let csrfToken = "";
let selectedPull = null;
let selectedDeployment = null;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function showError(message) {
  const box = $("#error");
  box.textContent = message;
  box.hidden = !message;
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json", ...(options.headers || {}) };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }
  if (options.method && options.method !== "GET") headers["X-CSRF-Token"] = csrfToken;
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error(`Request failed (${response.status}).`);
  }
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status}).`);
  return data;
}

function fillSelect(select, items, valueFor, labelFor, emptyText) {
  select.replaceChildren();
  const placeholder = node("option", "", emptyText);
  placeholder.value = "";
  select.append(placeholder);
  for (const item of items) {
    const option = node("option", "", labelFor(item));
    option.value = valueFor(item);
    select.append(option);
  }
}

function renderChecks(container, checks, available) {
  container.append(node("h3", "result-heading", "CI results"));
  if (!available) {
    container.append(node("p", "empty", "GitHub returned no checks or commit statuses for this commit. No CI result is inferred."));
    return;
  }
  for (const check of checks) {
    const row = node("div", "check");
    row.append(node("span", "", check.name));
    row.append(node("span", "", check.conclusion || check.status || "unknown"));
    container.append(row);
  }
}

function renderReview(result) {
  const container = $("#review-result");
  container.replaceChildren();
  const heading = node("h3", "result-heading", `Review for ${result.repository}#${result.pull_request}`);
  container.append(heading);
  if (result.review_url && result.review_url.startsWith("https://github.com/")) {
    const link = node("a", "meta", "Open pull request on GitHub");
    link.href = result.review_url;
    link.rel = "noopener noreferrer";
    container.append(link);
  }
  container.append(node("p", "meta", `Commit ${result.commit}`));
  renderChecks(container, result.checks, result.checks_available);
  container.append(node("h3", "result-heading", "Evidence-backed findings"));
  if (!result.issues.length) {
    const text = result.unverified_findings_excluded
      ? `No verified findings to show. ${result.unverified_findings_excluded} AI suggestion(s) without valid changed-line evidence were excluded.`
      : "No evidence-backed issues were identified in the supplied changes. This is an AI review, not a guarantee of correctness.";
    container.append(node("p", "empty", text));
    return;
  }
  for (const issue of result.issues) {
    const card = node("article", "finding");
    const title = node("h3");
    title.append(node("span", "badge", issue.severity));
    title.append(document.createTextNode(`${issue.file}:L${issue.line_start}–L${issue.line_end}`));
    card.append(title);
    card.append(node("p", "meta", `Confidence: ${Math.round(issue.confidence * 100)}%`));
    card.append(node("p", "", issue.why));
    card.append(node("blockquote", "", issue.evidence));
    card.append(node("strong", "", "Suggested fixes (ordered)"));
    const fixes = node("ol");
    for (const fix of issue.fixes) fixes.append(node("li", "", fix));
    card.append(fixes);
    container.append(card);
  }
  if (result.unverified_findings_excluded) {
    container.append(node("p", "meta", `${result.unverified_findings_excluded} suggestion(s) were excluded because their citations could not be verified against changed lines.`));
  }
}

function renderDeployment(result) {
  const container = $("#deployment-result");
  container.replaceChildren();
  container.append(node("h3", "result-heading", `Deployment: ${result.state}`));
  if (result.url) {
    const link = node("a", "meta", result.url);
    link.href = result.url.startsWith("https://") ? result.url : `https://${result.url}`;
    link.rel = "noopener noreferrer";
    link.target = "_blank";
    container.append(link);
  }
  container.append(node("p", "meta", `Deployment ${result.deployment_id} · Project ${result.project_id}`));
  if (result.commit) container.append(node("p", "meta", `Git commit ${result.commit}`));
  container.append(node("h3", "result-heading", "Recent deployment events"));
  if (!result.events.length) {
    container.append(node("p", "empty", "No build events were returned for this deployment."));
    return;
  }
  for (const event of result.events) {
    const card = node("div", "log-event");
    card.append(node("small", "", `${event.type}${event.created ? ` · ${new Date(event.created).toLocaleString()}` : ""}`));
    card.append(node("pre", "", event.text));
    container.append(card);
  }
}

async function loadRepositories() {
  const select = $("#repository");
  select.disabled = true;
  fillSelect(select, [], () => "", () => "", "Loading repositories…");
  const repos = await api("/api/github/repositories");
  fillSelect(
    select,
    repos,
    (repo) => repo.full_name,
    (repo) => `${repo.full_name}${repo.private ? " · private" : ""}`,
    repos.length ? "Choose a repository" : "No accessible repositories found",
  );
  select.disabled = false;
}

async function loadPullRequests(repository) {
  const select = $("#pull-request");
  select.disabled = true;
  $("#review-button").disabled = true;
  $("#decline-review").disabled = true;
  selectedPull = null;
  const parts = repository.split("/");
  const pulls = await api(`/api/github/repositories/${encodeURIComponent(parts[0])}/${encodeURIComponent(parts[1])}/pulls`);
  fillSelect(
    select,
    pulls,
    (pull) => String(pull.number),
    (pull) => `#${pull.number} · ${pull.title}`,
    pulls.length ? "Choose an open pull request" : "No open pull requests found",
  );
  select.disabled = false;
}

async function loadProjects() {
  const select = $("#project");
  select.disabled = true;
  const projects = await api("/api/vercel/projects");
  fillSelect(
    select,
    projects,
    (project) => project.id,
    (project) => `${project.name}${project.framework ? ` · ${project.framework}` : ""}`,
    projects.length ? "Choose a project" : "No accessible projects found",
  );
  select.disabled = false;
}

async function loadDeployments(projectId) {
  const select = $("#deployment");
  select.disabled = true;
  $("#inspect-button").disabled = true;
  selectedDeployment = null;
  const deployments = await api(`/api/vercel/projects/${encodeURIComponent(projectId)}/deployments`);
  fillSelect(
    select,
    deployments,
    (deployment) => deployment.id,
    (deployment) => `${deployment.state} · ${deployment.url || deployment.id}`,
    deployments.length ? "Choose a deployment" : "No deployments found",
  );
  select.disabled = false;
}

async function showSetup(message = "") {
  const status = await api("/api/status");
  $("#workspace").hidden = true;
  $("#setup").hidden = false;
  const checks = $("#setup-checks");
  checks.replaceChildren();
  const entries = [
    [status.github_oauth_configured, "GitHub App OAuth and callback URL"],
    [status.encryption_configured, "APP_ENCRYPTION_KEY for encrypted connector tokens"],
    [status.ai_gateway_configured, "Cloudflare Workers AI token and account ID for PR reviews"],
  ];
  for (const [ready, label] of entries) {
    checks.append(node("div", "", `${ready ? "✓ Ready" : "○ Required"} — ${label}`));
  }
  $("#github-login").hidden = status.github_oauth_configured !== true;
  $("#setup-error").textContent = message;
  $("#setup-error").hidden = !message;
}

async function initialize() {
  let state;
  try {
    state = await api("/api/session");
  } catch (error) {
    await showSetup(error.message);
    return;
  }
  if (!state.authenticated) {
    await showSetup();
    return;
  }
  csrfToken = state.csrf_token;
  $("#setup").hidden = true;
  $("#workspace").hidden = false;
  $("#account").hidden = false;
  $("#account-name").textContent = `@${state.login}`;
  $("#disconnect-vercel").hidden = !state.vercel_connected;
  $("#vercel-connect").hidden = state.vercel_connected;
  $("#vercel-selection").hidden = !state.vercel_connected;
  try {
    await loadRepositories();
    if (state.vercel_connected) await loadProjects();
  } catch (error) {
    showError(error.message);
  }
}

$("#repository").addEventListener("change", async (event) => {
  showError("");
  $("#review-result").replaceChildren();
  const value = event.target.value;
  if (!value) {
    $("#pull-request").disabled = true;
    $("#review-button").disabled = true;
    $("#decline-review").disabled = true;
    return;
  }
  try {
    await loadPullRequests(value);
  } catch (error) {
    showError(error.message);
  }
});

$("#pull-request").addEventListener("change", (event) => {
  selectedPull = event.target.value ? Number(event.target.value) : null;
  $("#review-button").disabled = !selectedPull;
  $("#decline-review").disabled = !selectedPull;
});

$("#review-button").addEventListener("click", async () => {
  const repository = $("#repository").value;
  if (!repository || !selectedPull) return;
  showError("");
  $("#review-button").disabled = true;
  $("#review-button").textContent = "Reviewing selected changes…";
  $("#review-result").replaceChildren(node("p", "empty", "Fetching the selected PR diff and available CI results, then requesting an AI review…"));
  try {
    const result = await api("/api/github/review", {
      method: "POST",
      body: { repository, pull_request: selectedPull, approved: true },
    });
    renderReview(result);
  } catch (error) {
    showError(error.message);
    $("#review-result").replaceChildren();
  } finally {
    $("#review-button").disabled = !selectedPull;
    $("#review-button").textContent = "Review selected PR";
  }
});

$("#decline-review").addEventListener("click", async () => {
  const repository = $("#repository").value;
  if (!repository || !selectedPull) return;
  try {
    await api("/api/github/review", {
      method: "POST",
      body: { repository, pull_request: selectedPull, approved: false },
    });
  } catch (error) {
    if (error.message !== "Review was not approved.") showError(error.message);
  }
  $("#review-result").replaceChildren(node("p", "empty", "Review declined. No GitHub diff was fetched and no model request was made."));
});

$("#project").addEventListener("change", async (event) => {
  showError("");
  $("#deployment-result").replaceChildren();
  if (!event.target.value) {
    $("#deployment").disabled = true;
    $("#inspect-button").disabled = true;
    $("#decline-inspection").disabled = true;
    return;
  }
  try {
    await loadDeployments(event.target.value);
  } catch (error) {
    showError(error.message);
  }
});

$("#deployment").addEventListener("change", (event) => {
  selectedDeployment = event.target.value || null;
  $("#inspect-button").disabled = !selectedDeployment;
  $("#decline-inspection").disabled = !selectedDeployment;
});

$("#inspect-button").addEventListener("click", async () => {
  const projectId = $("#project").value;
  if (!projectId || !selectedDeployment) return;
  showError("");
  $("#inspect-button").disabled = true;
  $("#decline-inspection").disabled = true;
  $("#inspect-button").textContent = "Inspecting selected deployment…";
  try {
    const result = await api("/api/vercel/inspect-deployment", {
      method: "POST",
      body: { project_id: projectId, deployment_id: selectedDeployment, approved: true },
    });
    renderDeployment(result);
  } catch (error) {
    showError(error.message);
  } finally {
    $("#inspect-button").disabled = !selectedDeployment;
    $("#inspect-button").textContent = "Inspect deployment";
  }
});

$("#decline-inspection").addEventListener("click", async () => {
  const projectId = $("#project").value;
  if (!projectId || !selectedDeployment) return;
  try {
    await api("/api/vercel/inspect-deployment", {
      method: "POST",
      body: { project_id: projectId, deployment_id: selectedDeployment, approved: false },
    });
  } catch (error) {
    if (error.message !== "Deployment inspection was not approved.") showError(error.message);
  }
  $("#deployment-result").replaceChildren(node("p", "empty", "Inspection declined. No Vercel API request was made."));
});

$("#vercel-connect").addEventListener("submit", async (event) => {
  event.preventDefault();
  showError("");
  const input = $("#vercel-token");
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    await api("/api/vercel/connect", { method: "POST", body: { token: input.value } });
    input.value = "";
    $("#vercel-connect").hidden = true;
    $("#vercel-selection").hidden = false;
    $("#disconnect-vercel").hidden = false;
    await loadProjects();
  } catch (error) {
    showError(error.message);
  } finally {
    button.disabled = false;
  }
});

$("#disconnect-vercel").addEventListener("click", async () => {
  if (!window.confirm("Disconnect Vercel and delete its stored token? Also revoke the token in Vercel, because Remo cannot revoke a manually created token for you.")) return;
  try {
    await api("/api/connectors/vercel", { method: "DELETE" });
    window.location.reload();
  } catch (error) {
    showError(error.message);
  }
});

$("#disconnect-github").addEventListener("click", async () => {
  if (!window.confirm("Disconnect GitHub and sign out? Your Vercel connection will remain stored.")) return;
  try {
    const result = await api("/api/connectors/github", { method: "DELETE" });
    if (!result.provider_revoked) {
      window.alert(`GitHub access was removed from Remo, but GitHub could not revoke the provider grant. Revoke it in GitHub settings. ${result.warning || ""}`);
    }
    window.location.reload();
  } catch (error) {
    showError(error.message);
  }
});

$("#delete-account").addEventListener("click", async () => {
  if (!window.confirm("Permanently delete your Remo account, stored connector tokens, and audit history? Remo will revoke GitHub; also revoke your Vercel token in Vercel.")) return;
  try {
    const result = await api("/api/account", { method: "DELETE" });
    const warnings = [];
    if (!result.github_revoked) warnings.push(`GitHub grant revocation failed: ${result.warning}`);
    if (result.vercel_revoke_required) warnings.push("Revoke your Vercel token in Vercel settings.");
    if (warnings.length) window.alert(warnings.join("\n"));
    window.location.reload();
  } catch (error) {
    showError(error.message);
  }
});

initialize();
