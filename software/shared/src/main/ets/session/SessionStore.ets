import { asset } from '@kit.AssetStoreKit';
import { util } from '@kit.ArkTS';
import { BusinessError } from '@kit.BasicServicesKit';

export class StoredSession {
  role: string = '';
  endpoint: string = '';
  token: string = '';
}

function aliasFor(role: string): Uint8Array {
  if (role !== 'parent' && role !== 'teacher') { throw new Error('无效应用角色'); }
  return new util.TextEncoder().encodeInto('beside.session.' + role + '.v1');
}

function queryFor(role: string): asset.AssetMap {
  const query: asset.AssetMap = new Map<asset.Tag, asset.Value>();
  query.set(asset.Tag.ALIAS, aliasFor(role));
  return query;
}

export async function readSession(role: string): Promise<StoredSession | null> {
  const query = queryFor(role);
  query.set(asset.Tag.RETURN_TYPE, asset.ReturnType.ALL);
  try {
    const rows = await asset.query(query);
    if (rows.length !== 1) { return null; }
    const secret = rows[0].get(asset.Tag.SECRET);
    if (!(secret instanceof Uint8Array)) { return null; }
    const session = JSON.parse(new util.TextDecoder().decodeToString(secret)) as StoredSession;
    if (session.role !== role || !/^[A-Za-z0-9_-]{43}$/.test(session.token)) { return null; }
    return session;
  } catch (e) {
    if ((e as BusinessError).code === 24000002) { return null; }
    throw new Error('系统安全存储不可用');
  }
}

export async function saveSession(session: StoredSession): Promise<void> {
  const query = queryFor(session.role);
  const attributes: asset.AssetMap = new Map<asset.Tag, asset.Value>();
  attributes.set(asset.Tag.SECRET, new util.TextEncoder().encodeInto(JSON.stringify(session)));
  try {
    await asset.update(query, attributes);
  } catch (e) {
    if ((e as BusinessError).code !== 24000002) { throw new Error('系统安全存储不可用'); }
    const entry = queryFor(session.role);
    entry.set(asset.Tag.SECRET, attributes.get(asset.Tag.SECRET) as Uint8Array);
    entry.set(asset.Tag.ACCESSIBILITY, asset.Accessibility.DEVICE_UNLOCKED);
    await asset.add(entry);
  }
}

export async function clearSession(role: string): Promise<void> {
  try { await asset.remove(queryFor(role)); }
  catch (e) {
    if ((e as BusinessError).code !== 24000002) { throw new Error('无法清除系统安全存储'); }
  }
}
