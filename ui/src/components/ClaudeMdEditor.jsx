import { Show, createSignal, onMount } from 'solid-js';

import { getClaudeMd, saveClaudeMd } from '../api';

/** Edits ~/.claude/CLAUDE.local.md, the user's half of the global Claude instructions (the bundled
 *  ~/.claude/CLAUDE.md imports it and is replaced on every app update, so it isn't editable here).
 *
 *  Saves are optimistic: each carries the version it was loaded at, and if the file was changed
 *  from a terminal meanwhile the save is refused rather than overwriting that change.
 *  `props.onDirty` reports unsaved edits, so the dialog can ask before closing over them.
 */
export function ClaudeMdEditor(props) {
  const [loaded, setLoaded] = createSignal(null); // { content, version } as last read or saved
  const [draft, setDraft] = createSignal('');
  const [saving, setSaving] = createSignal(false);
  const [status, setStatus] = createSignal('');
  const [error, setError] = createSignal('');
  const [conflict, setConflict] = createSignal(null);

  const dirty = () => loaded() !== null && draft() !== loaded().content;

  function show(file) {
    setLoaded(file);
    setDraft(file.content);
    setConflict(null);
    props.onDirty?.(false);
  }

  async function load() {
    setError('');
    try {
      show(await getClaudeMd());
    } catch (err) {
      setError(err.message || String(err));
    }
  }

  async function save() {
    setError('');
    setStatus('');
    setSaving(true);
    try {
      show(await saveClaudeMd(draft(), loaded().version));
      setStatus('Saved. New Claude sessions will pick it up.');
    } catch (err) {
      if (err.status === 409 && err.data?.current) setConflict(err.data.current);
      setError(err.message || String(err));
    } finally {
      setSaving(false);
    }
  }

  function edit(value) {
    setDraft(value);
    setStatus('');
    props.onDirty?.(dirty());
  }

  onMount(load);

  return (
    <>
      <textarea
        class="wb-claude-md"
        spellcheck={false}
        placeholder="Instructions Claude should follow in every workspace…"
        value={draft()}
        disabled={loaded() === null}
        onInput={(e) => edit(e.currentTarget.value)}
        onKeyDown={(e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === 's') {
            e.preventDefault();
            if (dirty() && !saving()) save();
          }
        }}
      />
      <p class="wb-hint">
        Saved to <code>~/.claude/CLAUDE.local.md</code>, which Claude reads in every workspace
        alongside the workbench's own notes. Sessions already running keep what they started with.
      </p>
      <Show when={error()}>
        <p class="wb-error">{error()}</p>
      </Show>
      <div class="wb-actions">
        <Show when={status()}>
          <span class="wb-status good wb-claude-md-status">{status()}</span>
        </Show>
        <Show when={conflict()}>
          <button class="wb-btn" type="button" onClick={() => show(conflict())}>
            Load theirs (discard mine)
          </button>
        </Show>
        <button class="wb-btn" type="button" disabled={!dirty() || saving()} onClick={save}>
          {saving() ? 'Saving…' : 'Save'}
        </button>
      </div>
    </>
  );
}
