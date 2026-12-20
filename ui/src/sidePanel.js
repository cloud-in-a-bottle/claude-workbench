import { createSignal } from 'solid-js';

import * as api from './api';

export const HOME_URL = '/static/side-panel-home.html';

/** How often an open page re-reads which workspaces have a panel and what each shows. They're set
 *  from a terminal (the /side-by-side skill), so nothing else would tell the page they changed. */
const POLL_MS = 3000;

/** Every workspace's panel, keyed by workspace id, as `{ url, revision }`: `url` null for the home
 *  page. Null until the first listing has landed, which is different from "no panels": a layout
 *  restored before then must not sweep its panel away. */
const [panels, setPanels] = createSignal(null);

export const sidePanelsLoaded = () => panels() !== null;

/** A workspace's panel, or undefined when it has none (or nothing is known yet). */
export function sidePanel(workspaceId) {
  return panels()?.[workspaceId];
}

function put(panel) {
  setPanels((all) => ({ ...(all || {}), [panel.workspace_id]: { url: panel.url, revision: panel.revision } }));
}

function apply(listing) {
  setPanels(Object.fromEntries(listing.panels.map((p) => [p.workspace_id, { url: p.url, revision: p.revision }])));
}

export async function refreshSidePanels() {
  apply(await api.listSidePanels());
}

/** Show `url` in a workspace's panel, opening one if it has none. Saved server-side, like the
 *  terminals: the skill opens panels the same way, and the next poll would otherwise undo it. */
export async function showInSidePanel(workspaceId, url) {
  put(await api.showSidePanel(workspaceId, url));
}

/** Close a workspace's panel. Dropped locally first, so the layout doesn't put it back between
 *  now and the server hearing about it. */
export async function closeSidePanel(workspaceId) {
  setPanels((all) => {
    if (!all || !(workspaceId in all)) return all;
    const next = { ...all };
    delete next[workspaceId];
    return next;
  });
  await api.closeSidePanel(workspaceId);
}

/** Follow the server's panels while the page is being looked at. A failed poll keeps them as they
 *  are; the next one tries again. */
export function watchSidePanels() {
  const tick = () => {
    if (document.visibilityState !== 'visible') return;
    refreshSidePanels().catch(() => {});
  };
  setInterval(tick, POLL_MS);
  document.addEventListener('visibilitychange', tick);
}
