import type { StoreData } from './metrics';

export type Draft = { id: string; supplierId: string; productId: string; quantity: number };
export type Workspace = StoreData & { storeName: string; ownerName: string; ownerNameConfirmed: boolean; target: number; drafts: Draft[] };
export type WorkspaceEnvelope = {
  workspace: Workspace; revision: number; initialized: boolean;
  database_provider: 'sqlite' | 'postgres'; updated_at: string | null;
  data_source: 'empty' | 'browser_import' | 'database';
};
export const LEGACY_STORAGE = 'kana-workspace-v1';
export const emptyWorkspace = (): Workspace => ({ products: [], sales: [], customers: [], suppliers: [], expenses: [], drafts: [], storeName: 'Business Copilot', ownerName: '', ownerNameConfirmed: false, target: 20000 });

export function isWorkspace(value: unknown): value is Workspace {
  if (!value || typeof value !== 'object') return false;
  const v = value as Record<string, unknown>;
  return ['products', 'sales', 'customers', 'suppliers', 'expenses', 'drafts'].every(key => Array.isArray(v[key]))
    && typeof v.storeName === 'string' && typeof v.ownerName === 'string' && typeof v.ownerNameConfirmed === 'boolean'
    && typeof v.target === 'number' && Number.isFinite(v.target) && v.target > 0;
}

/** Never seed records or overwrite the original browser copy during cutover. */
export function readLegacyWorkspace(storage: Pick<Storage, 'getItem'>): Workspace | null {
  try {
    const raw = storage.getItem(LEGACY_STORAGE);
    if (!raw) return null;
    const v = JSON.parse(raw);
    const normalized = { ...v, ownerName: typeof v.ownerName === 'string' ? v.ownerName.slice(0, 80) : '', ownerNameConfirmed: v.ownerNameConfirmed === true, drafts: v.drafts ?? [] };
    return isWorkspace(normalized) ? normalized : null;
  } catch { return null; }
}

export class WorkspaceError extends Error {
  constructor(message: string, public status: number) { super(message); }
}
export async function workspaceRequest(method = 'GET', body?: unknown, path = '/api/workspace', fetchImpl = fetch): Promise<WorkspaceEnvelope> {
  const response = await fetchImpl(path, { method, cache: 'no-store', headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
  if (!response.ok) {
    const detail = response.status === 409
      ? 'The database changed in another session. Reload the latest records before saving again.'
      : response.status === 422 ? 'These records could not be saved. Check the entered values and relationships.'
      : 'Cannot confirm the database connection. Reload to check whether your last change was saved.';
    throw new WorkspaceError(detail, response.status);
  }
  const result: WorkspaceEnvelope = await response.json();
  if (!isWorkspace(result.workspace) || !Number.isInteger(result.revision) || result.revision < 0 || typeof result.initialized !== 'boolean' || !['sqlite', 'postgres'].includes(result.database_provider)) throw new WorkspaceError('The database returned an invalid workspace. Reload before making changes.', 502);
  return result;
}
