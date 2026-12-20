/** Thin wrapper over the workbench's JSON API. Every call throws an Error carrying the server's
 *  own message, so callers can put it straight in front of the user. */
async function result(resp, method, url) {
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch (_) {
    data = null; // an error page from somewhere in front of us, not the app
  }
  if (!resp.ok) {
    const err = new Error((data && (data.message || data.error)) || `${method} ${url} failed (${resp.status})`);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

async function request(method, url, body, { timeoutMs } = {}) {
  const resp = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: timeoutMs ? AbortSignal.timeout(timeoutMs) : undefined,
  });
  return result(resp, method, url);
}

export const listProjects = () => request('GET', '/api/projects');
export const createProject = (repoUrl, name, setup, defaultBranch) =>
  request('POST', '/api/projects', { repo_url: repoUrl, name, setup, default_branch: defaultBranch });
export const updateProject = (id, patch) => request('PATCH', `/api/projects/${encodeURIComponent(id)}`, patch);
export const deleteProject = (id) => request('DELETE', `/api/projects/${encodeURIComponent(id)}`);
/** Sidebar order. Each takes the complete list, and a 409 means it was built from a stale one. */
export const reorderProjects = (ids) => request('PUT', '/api/projects/order', { ids });
export const reorderWorkspaces = (projectId, names) =>
  request('PUT', `/api/projects/${encodeURIComponent(projectId)}/workspace-order`, { names });

export const createWorkspace = (projectId, name, ref, billing) =>
  request('POST', '/api/workspaces', { project_id: projectId, name, ref, billing });
const workspacePath = (workspaceId) => workspaceId.split('/').map(encodeURIComponent).join('/');

export const deleteWorkspace = (workspaceId) => request('DELETE', `/api/workspaces/${workspacePath(workspaceId)}`);

/** Close everything a workspace is running and file it under the project's archived section. The
 *  directory is left alone; unarchiving reopens the terminals with their conversations resumed. */
export const archiveWorkspace = (workspaceId) =>
  request('POST', `/api/workspaces/${workspacePath(workspaceId)}/archive`);
export const unarchiveWorkspace = (workspaceId) =>
  request('POST', `/api/workspaces/${workspacePath(workspaceId)}/unarchive`);

/** Git status for every workspace in one call — see the sidebar's status dots. */
export const listWorkspaceStatus = () => request('GET', '/api/workspaces/status');

/** What Claude is doing in each workspace, as its own sessions reported it. */
export const listWorkspaceAgents = () => request('GET', '/api/workspaces/agents');

export const listTabs = (workspaceId, opts) =>
  request('GET', `/api/tabs?workspace=${encodeURIComponent(workspaceId)}`, undefined, opts);
export const createTab = (workspaceId, label) => request('POST', '/api/tabs', { workspace_id: workspaceId, label });
export const deleteTab = (tabId) => request('DELETE', `/api/tabs/${encodeURIComponent(tabId)}`);
export const kickTab = (tabId) => request('POST', `/api/tabs/${encodeURIComponent(tabId)}/kick`);

/** Store an image from the browser's clipboard; resolves to the path it was given in the
 *  container. Sent as raw bytes rather than JSON so a screenshot isn't base64'd on the way. */
export async function uploadPastedImage(blob) {
  const url = '/api/pasted-images';
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': blob.type || 'application/octet-stream' },
    body: blob,
  });
  return result(resp, 'POST', url);
}

/** Put a file from the browser in the root of a workspace; resolves to `{ path, name }`, where
 *  `name` has a number added if a file by that name was already there. Sent as raw bytes. */
export async function uploadWorkspaceFile(workspaceId, file) {
  const url = `/api/workspaces/${workspacePath(workspaceId)}/files?filename=${encodeURIComponent(file.name)}`;
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: file,
  });
  return result(resp, 'POST', url);
}

export const getUiSettings = () => request('GET', '/api/ui/settings');
export const saveUiSettings = (patch) => request('POST', '/api/ui/settings', patch);

/** Workbench settings: which billing mode new workspaces get, whether each one has
 *  credentials, and how long archived workspaces are kept. The subscription half runs `claude auth status` in the container, so this is a
 *  request to make on demand rather than on a poll. */
export const getSettings = () => request('GET', '/api/settings');
export const saveSettings = (patch) => request('POST', '/api/settings', patch);

/** The user's own global Claude instructions, ~/.claude/CLAUDE.local.md. A save carries the
 *  `version` it was loaded at, and fails with a 409 (whose `data.current` is the file as it now
 *  is) if the file was changed elsewhere in the meantime. */
export const getClaudeMd = () => request('GET', '/api/claude-md');
export const saveClaudeMd = (content, version) => request('PUT', '/api/claude-md', { content, version });

export const listEditors = () => request('GET', '/api/editor');
export const startEditor = (workspaceId) => request('POST', '/api/editor', { workspace_id: workspaceId });
export const stopEditor = (workspaceId) => request('DELETE', `/api/editor/${workspacePath(workspaceId)}`);

/** The side-by-side panels, one per workspace at most. `url` is null for the panel's home page. */
export const listSidePanels = () => request('GET', '/api/side-panel');
export const showSidePanel = (workspaceId, url) =>
  request('POST', '/api/side-panel', { workspace_id: workspaceId, url });
export const closeSidePanel = (workspaceId) => request('DELETE', `/api/side-panel/${workspacePath(workspaceId)}`);
