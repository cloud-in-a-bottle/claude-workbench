import { createEffect, on, onCleanup } from 'solid-js';

import { HOME_URL, closeSidePanel, showInSidePanel, sidePanel } from '../sidePanel';
import { theme } from '../store';

/** A workspace's side-by-side panel: a URL bar over an iframe, in a dockview panel beside its
 *  terminals. What it shows is the server's to say (see sidePanel.js); this only displays it. */
export function SidePanel(props) {
  let frame;
  let input;

  const panel = () => sidePanel(props.workspaceId);
  const src = () => panel()?.url || HOME_URL;

  // Navigated on every revision, not just on a new URL: being shown again at the same URL means
  // whatever is behind it was restarted, and the page should be reloaded to match.
  createEffect(
    on(
      () => panel()?.revision,
      (revision) => {
        if (revision !== undefined) frame.src = src();
      },
    ),
  );

  function navigate(e) {
    e.preventDefault();
    const value = input.value.trim();
    if (!value) return;
    showInSidePanel(props.workspaceId, value).catch((err) => console.warn('could not show the URL', err));
  }

  function reload() {
    try {
      frame.contentWindow.location.reload();
    } catch (_) {
      frame.src = src(); // cross-origin: the frame won't let us in, but a fresh src is as good
    }
  }

  /** The page is wanted in a real tab now, so the panel has done its job and goes away. */
  function openInTab() {
    window.open(src(), '_blank');
    closeSidePanel(props.workspaceId).catch((err) => console.warn('could not close the side panel', err));
  }

  // The panel's home page is a separate same-origin document, so it can be restyled in place. Only
  // the workbench's own pages, though: a dev server behind /proxy/ is same-origin too, and its
  // <html> attributes are its own business.
  createEffect(() => {
    const name = theme();
    if (!frame) return;
    const paint = () => {
      try {
        if (!frame.contentWindow.location.pathname.startsWith('/static/')) return;
        frame.contentDocument?.documentElement?.setAttribute('data-theme', name);
      } catch (_) {
        /* cross-origin: not ours to touch */
      }
    };
    paint();
    frame.addEventListener('load', paint);
    onCleanup(() => frame.removeEventListener('load', paint));
  });

  return (
    <div class="side-panel">
      <form class="side-panel-bar" onSubmit={navigate}>
        <input class="side-panel-url" ref={input} value={panel()?.url || ''} spellcheck={false} aria-label="Side panel URL" />
        <button class="sp-btn" type="button" title="Reload" onClick={reload}>
          &#8635;
        </button>
        <button class="sp-btn" type="button" title="Open in a new tab and close this panel" onClick={openInTab}>
          &#8599;
        </button>
      </form>
      <iframe class="side-panel-frame" ref={frame} title={`side panel for ${props.workspaceId}`} />
    </div>
  );
}
