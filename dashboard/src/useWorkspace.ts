import { useCallback, useEffect, useRef, useState } from 'react';
import { emptyWorkspace, workspaceRequest, type Workspace, type WorkspaceEnvelope } from './workspace';

export function useWorkspace() {
  const [snapshot, setSnapshot] = useState<WorkspaceEnvelope | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const current = useRef(snapshot);
  const busy = useRef(false);
  const mounted = useRef(true);
  const mutationFailed = useRef(false);
  const empty = useRef(emptyWorkspace());
  const apply = (value: WorkspaceEnvelope) => { current.current = value; if (mounted.current) setSnapshot(value); };
  const reload = useCallback(async (manual = false) => {
    if (busy.current || (mutationFailed.current && !manual)) return;
    busy.current = true;
    try { const result = await workspaceRequest(); if (mounted.current) { apply(result); mutationFailed.current = false; setError(''); } }
    catch (cause) { if (mounted.current) setError(cause instanceof Error ? cause.message : 'Cannot reach the database. Start the backend and reload.'); }
    finally { busy.current = false; if (mounted.current) setLoading(false); }
  }, []);
  useEffect(() => {
    mounted.current = true;
    void reload();
    const refresh = () => { if (!document.hidden) void reload(); };
    const timer = setInterval(refresh, 15000);
    window.addEventListener('focus', refresh);
    return () => { mounted.current = false; clearInterval(timer); window.removeEventListener('focus', refresh); };
  }, [reload]);
  async function save(update: (workspace: Workspace) => Workspace, importing = false) {
    if (!current.current || mutationFailed.current) return false;
    if (busy.current) { setError('Records are refreshing. Try saving again after the refresh finishes.'); return false; }
    busy.current = true; setSaving(true); setError('');
    try {
      const result = await workspaceRequest(importing ? 'POST' : 'PUT', {
        workspace: update(current.current.workspace), expected_revision: current.current.revision,
        ...(importing ? { source: 'browser_import' } : {}),
      }, importing ? '/api/workspace/import' : '/api/workspace');
      if (mounted.current) apply(result);
      return true;
    } catch (cause) {
      mutationFailed.current = true;
      if (mounted.current) setError(cause instanceof Error ? cause.message : 'Could not save to the database. Reload to check your records.');
      return false;
    } finally { busy.current = false; if (mounted.current) setSaving(false); }
  }
  return { data: snapshot?.workspace ?? empty.current, snapshot, loading, saving, error, reload, save };
}
