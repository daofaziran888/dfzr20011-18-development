/** 移动查验包本地缓存：手机拿到完整文件后，断网也能从缓存打开成套材料。 */
import type { PackManifest } from '@/api/mobile-pack'

const CACHE_KEY = 'watershed_mobile_pack_cache_v1'
const LATEST_KEY = 'watershed_mobile_pack_latest_v1'

export interface CachedPack {
  manifest: PackManifest
  cachedAt: string
}

type CacheMap = Record<string, CachedPack>

function readMap(): CacheMap {
  try {
    const raw = localStorage.getItem(CACHE_KEY)
    return raw ? (JSON.parse(raw) as CacheMap) : {}
  } catch {
    return {}
  }
}

function writeMap(map: CacheMap): void {
  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify(map))
  } catch {
    // 存储满或隐私模式下静默降级：本次会话仍可查看
  }
}

/** 出具/下载成功后把冻结清单写入本机缓存，作为无网打开的成套材料。 */
export function cachePack(manifest: PackManifest): CachedPack {
  const map = readMap()
  const entry: CachedPack = { manifest, cachedAt: new Date().toISOString() }
  map[manifest.package_id] = entry
  writeMap(map)
  try {
    localStorage.setItem(LATEST_KEY, manifest.package_id)
  } catch {
    /* ignore */
  }
  return entry
}

export function getCachedPack(packageId?: string | null): CachedPack | null {
  const map = readMap()
  if (packageId && map[packageId]) return map[packageId]
  let latestId: string | null = null
  try {
    latestId = localStorage.getItem(LATEST_KEY)
  } catch {
    latestId = null
  }
  if (latestId && map[latestId]) return map[latestId]
  const entries = Object.values(map)
  return entries.sort((a, b) => (a.cachedAt < b.cachedAt ? 1 : -1))[0] ?? null
}

export function listCachedPacks(): CachedPack[] {
  return Object.values(readMap()).sort((a, b) => (a.cachedAt < b.cachedAt ? 1 : -1))
}

/** 与后端 canonical_json（sort_keys + 无空白 + 不转义中文）对齐的规范化序列化。 */
export function canonicalize(value: unknown): string {
  if (value === null || value === undefined) return 'null'
  if (typeof value === 'string') return JSON.stringify(value)
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return `[${value.map(canonicalize).join(',')}]`
  if (typeof value === 'object') {
    const record = value as Record<string, unknown>
    const parts = Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonicalize(record[key])}`)
    return `{${parts.join(',')}}`
  }
  return 'null'
}

/** 校验缓存清单哈希，证明本地材料与出具时清单成套一致、未被篡改。 */
export async function verifyManifestHash(manifest: PackManifest): Promise<boolean> {
  const expected = manifest.manifest_sha256
  if (!expected || !globalThis.crypto?.subtle) return false
  const { manifest_sha256: _hash, ...rest } = manifest
  void _hash
  const canonical = canonicalize(rest)
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(canonical))
  const actual = Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
  return actual === expected
}
