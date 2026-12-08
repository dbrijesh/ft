/**
 * TreasuryHub SDK for TypeScript (spec 12.2). Same surface as the Python SDK:
 *
 *   const client = new TreasuryHub(baseUrl, clientId, clientSecret)
 *   const upload = await client.files.upload(file, { mailbox: 'integrated-payables', pgp: true, expectedCount: 412 })
 *   await upload.wait('validated')
 *   for await (const ack of client.acks.stream({ since })) { ... }
 *   await client.payments.status({ endToEndId: 'INV-2291' })
 *   await client.mapping.test({ profile: 'ap-export', file })
 *
 * In a browser, never ship the client secret: create a short-lived token on your backend and use
 * `TreasuryHub.withToken(baseUrl, token)` (the upload widget does this).
 */
export class TreasuryHubError extends Error {
  constructor(public status: number, public code: string, message: string, public fieldErrors: { field: string; message: string }[] = []) {
    super(message)
  }
}

export interface UploadOptions {
  mailbox?: string
  pgp?: boolean
  expectedCount?: number
  expectedTotal?: string
  filename?: string
}

type FileLike = Blob | Uint8Array | string

const RETRY = new Set([429, 502, 503, 504])
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

async function sha512Hex(data: Uint8Array): Promise<string> {
  const d = await crypto.subtle.digest('SHA-512', data)
  return Array.from(new Uint8Array(d)).map((b) => b.toString(16).padStart(2, '0')).join('')
}

async function toBytes(f: FileLike): Promise<Uint8Array> {
  if (typeof f === 'string') return new TextEncoder().encode(f)
  if (f instanceof Uint8Array) return f
  return new Uint8Array(await f.arrayBuffer())
}

export class TreasuryHub {
  private token: string | null = null
  private tokenExp = 0
  private bankKeyCache: string | null = null
  readonly files = new Files(this)
  readonly acks = new Acks(this)
  readonly payments = new Payments(this)
  readonly mapping = new Mapping(this)

  constructor(readonly baseUrl: string, private clientId?: string, private clientSecret?: string, private retries = 4) {
    this.baseUrl = baseUrl.replace(/\/$/, '')
  }

  static withToken(baseUrl: string, token: string, expiresInSeconds = 1800): TreasuryHub {
    const c = new TreasuryHub(baseUrl)
    c.token = token
    c.tokenExp = Date.now() + expiresInSeconds * 1000
    return c
  }

  private async auth(): Promise<string> {
    if (this.token && Date.now() < this.tokenExp - 60_000) return this.token
    if (!this.clientId || !this.clientSecret) throw new TreasuryHubError(401, 'token_expired', 'The access token expired. Get a new one from your backend.')
    const r = await fetch(`${this.baseUrl}/api/oauth/token`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ grant_type: 'client_credentials', client_id: this.clientId, client_secret: this.clientSecret }),
    })
    await TreasuryHub.raise(r)
    const b = await r.json()
    this.token = b.access_token
    this.tokenExp = Date.now() + (b.expires_in ?? 1800) * 1000
    return this.token!
  }

  private static async raise(r: Response): Promise<void> {
    if (r.ok) return
    let e: any = {}
    try { e = (await r.json()).error ?? {} } catch { /* not json */ }
    throw new TreasuryHubError(r.status, e.code ?? 'http_error', e.message ?? r.statusText, e.field_errors ?? [])
  }

  /** Retries transient failures; writes reuse one Idempotency-Key across retries so they apply once. */
  async request<T = any>(method: string, path: string, init: { body?: BodyInit; json?: unknown; raw?: boolean } = {}): Promise<T> {
    const headers: Record<string, string> = {}
    if (method !== 'GET') headers['Idempotency-Key'] = crypto.randomUUID()
    let body = init.body
    if (init.json !== undefined) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(init.json) }
    let delay = 500
    for (let attempt = 0; ; attempt++) {
      headers.Authorization = `Bearer ${await this.auth()}`
      let r: Response
      try {
        r = await fetch(`${this.baseUrl}${path}`, { method, headers, body })
      } catch (err) {
        if (attempt >= this.retries) throw err
        await sleep(delay); delay *= 2; continue
      }
      if (r.status === 401 && attempt === 0 && this.clientSecret) { this.token = null; continue }
      if (RETRY.has(r.status) && attempt < this.retries) { await sleep(Number(r.headers.get('Retry-After') ?? 0) * 1000 || delay); delay *= 2; continue }
      await TreasuryHub.raise(r)
      if (init.raw) return r as unknown as T
      return (r.headers.get('content-type') ?? '').startsWith('application/json') ? r.json() : (r.text() as any)
    }
  }

  async bankKey(): Promise<string> {
    this.bankKeyCache ??= (await this.request('GET', '/api/sdk/bank-key')).public_key
    return this.bankKeyCache!
  }
}

export class Upload {
  constructor(private c: TreasuryHub, readonly paymentFileId: string | null, readonly outcome: string, readonly message: string, readonly raw: any) {}

  status(): Promise<any> {
    if (!this.paymentFileId) return Promise.resolve({ status: this.outcome, message: this.message })
    return this.c.request('GET', `/api/sdk/files/${this.paymentFileId}`)
  }

  async wait(until: 'validated' | 'submitted' = 'validated', timeoutMs = 300_000, pollMs = 2000): Promise<any> {
    const end = Date.now() + timeoutMs
    for (;;) {
      const st = await this.status()
      if (['failed', 'cancelled', 'refused', 'blocked', 'held'].includes(st.status)) throw new TreasuryHubError(422, st.status, st.message ?? `File ${st.status}`)
      if ((until === 'validated' && st.validated) || st.status === until) return st
      if (Date.now() > end) throw new Error(`File did not reach ${until} in time (status ${st.status}).`)
      await sleep(pollMs)
    }
  }
}

class Files {
  constructor(private c: TreasuryHub) {}

  async upload(file: FileLike, opts: UploadOptions = {}): Promise<Upload> {
    let bytes = await toBytes(file)
    let name = opts.filename ?? (typeof Blob !== 'undefined' && file instanceof Blob && 'name' in file ? (file as File).name : 'upload.csv')
    const form = new FormData()
    form.set('mailbox', opts.mailbox ?? 'integrated-payables')
    if (opts.pgp) {
      // optional dependency: openpgp
      const openpgp: any = await import(/* @vite-ignore */ 'openpgp' as string)
      const key = await openpgp.readKey({ armoredKey: await this.c.bankKey() })
      const enc = await openpgp.encrypt({ message: await openpgp.createMessage({ binary: bytes }), encryptionKeys: key })
      bytes = new TextEncoder().encode(enc as string)
      name += '.pgp'
    } else {
      form.set('sha512', await sha512Hex(bytes))
    }
    if (opts.expectedCount !== undefined) form.set('expected_count', String(opts.expectedCount))
    if (opts.expectedTotal !== undefined) form.set('expected_total', opts.expectedTotal)
    form.set('file', new Blob([bytes]), name)
    const r = await this.c.request('POST', '/api/sdk/files/upload', { body: form })
    return new Upload(this.c, r.payment_file_id ?? null, r.outcome, r.message ?? '', r)
  }
}

class Acks {
  constructor(private c: TreasuryHub) {}

  async list(since?: string): Promise<any[]> {
    const r = await this.c.request('GET', '/api/payables/acks?page_size=50&sort=created_at')
    return (r.items ?? []).filter((a: any) => !since || String(a.created_at) > since)
  }

  async *stream(opts: { since?: string; pollMs?: number; signal?: AbortSignal } = {}): AsyncGenerator<any> {
    let last = opts.since
    while (!opts.signal?.aborted) {
      for (const a of await this.list(last)) {
        if (!last || String(a.created_at) > last) last = String(a.created_at)
        yield a
      }
      await sleep(opts.pollMs ?? 10_000)
    }
  }

  async download(id: string): Promise<Blob> {
    const r: Response = await this.c.request('GET', `/api/payables/acks/${id}/download`, { raw: true })
    return r.blob()
  }
}

class Payments {
  constructor(private c: TreasuryHub) {}
  status(q: { endToEndId?: string; reference?: string }): Promise<any[]> {
    const qs = q.endToEndId ? `end_to_end_id=${encodeURIComponent(q.endToEndId)}` : `reference=${encodeURIComponent(q.reference ?? '')}`
    return this.c.request('GET', `/api/sdk/payments/status?${qs}`).then((r) => r.items)
  }
}

class Mapping {
  constructor(private c: TreasuryHub) {}
  async test(q: { profile: string; file: FileLike; filename?: string }): Promise<any> {
    const form = new FormData()
    form.set('profile', q.profile)
    form.set('file', new Blob([await toBytes(q.file)]), q.filename ?? 'sample.csv')
    return this.c.request('POST', '/api/sdk/mapping/test', { body: form })
  }
  pull(profile: string): Promise<string> { return this.c.request('GET', `/api/sdk/mapping/${encodeURIComponent(profile)}.yaml`) }
  async push(yamlText: string, filename = 'profile.yaml'): Promise<any> {
    const form = new FormData()
    form.set('file', new Blob([yamlText], { type: 'application/yaml' }), filename)
    return this.c.request('POST', '/api/sdk/mapping/push', { body: form })
  }
}

/** Webhook signature check: `sha256=<hex hmac of body>` or `t=<unix>,v1=<hex hmac of "t.body">` (Node 18+ or browsers). */
export async function verifyWebhook(body: Uint8Array | string, header: string, secret: string, toleranceSeconds = 300): Promise<boolean> {
  const enc = new TextEncoder()
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const raw = typeof body === 'string' ? enc.encode(body) : body
  const hex = async (data: Uint8Array) => Array.from(new Uint8Array(await crypto.subtle.sign('HMAC', key, data)))
    .map((b) => b.toString(16).padStart(2, '0')).join('')
  const same = (a: string, b: string) => a.length === b.length && [...a].reduce((acc, ch, i) => acc | (ch.charCodeAt(0) ^ b.charCodeAt(i)), 0) === 0
  if (header.startsWith('sha256=')) return same(await hex(raw), header.slice(7))
  const parts = Object.fromEntries(header.split(',').map((p) => p.split('=', 2) as [string, string]))
  const ts = Number(parts.t)
  if (!ts || Math.abs(Date.now() / 1000 - ts) > toleranceSeconds) return false
  const signed = new Uint8Array([...enc.encode(`${ts}.`), ...raw])
  return same(await hex(signed), parts.v1 ?? '')
}
