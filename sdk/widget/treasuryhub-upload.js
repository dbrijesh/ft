/**
 * <treasuryhub-upload mailbox="integrated-payables" base-url="https://th.example.test" token-url="/treasuryhub/token">
 *
 * An upload box for a customer's ERP or intranet page (spec 12.9). Sign-in uses a short-lived token that the customer's
 * own backend gets with the SDK (client credentials stay on the server). The widget uploads, shows the mapping result
 * summary, and offers confirm, which opens TreasuryHub to send the file for approval.
 *
 * Attributes: mailbox, base-url, token-url (GET returns {"access_token", "expires_in"}), portal-url (optional).
 * Events: th-uploaded {paymentFileId}, th-validated {status}, th-error {message}.
 * Styling follows TreasuryHub: white, green #54B848, Inter, flat, sentence case.
 */
const CSS = `
:host { display: block; font-family: Inter, system-ui, sans-serif; color: #1f2933; }
.box { border: 1px solid #d9dee3; border-radius: 8px; padding: 20px; background: #fff; }
.drop { border: 2px dashed #c5ccd3; border-radius: 8px; padding: 28px; text-align: center; cursor: pointer; }
.drop.over { border-color: #54B848; background: #f3faf1; }
h3 { margin: 0 0 12px; font-size: 16px; font-weight: 600; }
p { margin: 6px 0; font-size: 14px; }
.muted { color: #5f6b76; }
.row { display: flex; justify-content: space-between; font-size: 14px; padding: 4px 0; border-bottom: 1px solid #eef1f4; }
button { font: inherit; border: 0; border-radius: 6px; padding: 8px 16px; background: #54B848; color: #fff; cursor: pointer; }
button.secondary { background: #fff; color: #1f2933; border: 1px solid #c5ccd3; }
button:disabled { opacity: .5; cursor: default; }
.err { color: #b42318; }
.actions { display: flex; gap: 8px; margin-top: 14px; }
input[type=file] { display: none; }
`

class TreasuryHubUpload extends HTMLElement {
  static get observedAttributes() { return ['mailbox', 'base-url', 'token-url', 'portal-url'] }

  constructor() {
    super()
    this.root = this.attachShadow({ mode: 'open' })
    this.state = { phase: 'idle', file: null, result: null, error: null }
    this.token = null
    this.tokenExp = 0
  }

  connectedCallback() { this.render() }
  attributeChangedCallback() { this.render() }

  get baseUrl() { return (this.getAttribute('base-url') || '').replace(/\/$/, '') }

  async getToken() {
    if (this.token && Date.now() < this.tokenExp - 30000) return this.token
    const url = this.getAttribute('token-url')
    if (!url) throw new Error('The widget has no token-url. Ask your IT team to set it up.')
    const r = await fetch(url, { credentials: 'include' })
    if (!r.ok) throw new Error('Could not sign in to TreasuryHub. Sign in to this site again and retry.')
    const b = await r.json()
    this.token = b.access_token
    this.tokenExp = Date.now() + (b.expires_in || 600) * 1000
    return this.token
  }

  async api(method, path, body) {
    const r = await fetch(this.baseUrl + path, { method, body, headers: { Authorization: `Bearer ${await this.getToken()}` } })
    const ct = r.headers.get('content-type') || ''
    const data = ct.startsWith('application/json') ? await r.json() : await r.text()
    if (!r.ok) throw new Error((data && data.error && data.error.message) || `TreasuryHub answered ${r.status}.`)
    return data
  }

  async sha512(buf) {
    const d = await crypto.subtle.digest('SHA-512', buf)
    return Array.from(new Uint8Array(d)).map((b) => b.toString(16).padStart(2, '0')).join('')
  }

  async upload(file) {
    this.set({ phase: 'uploading', file, error: null, result: null })
    try {
      const buf = await file.arrayBuffer()
      const form = new FormData()
      form.set('mailbox', this.getAttribute('mailbox') || 'integrated-payables')
      form.set('sha512', await this.sha512(buf))
      form.set('file', new Blob([buf]), file.name)
      const res = await this.api('POST', '/api/sdk/files/upload', form)
      if (res.outcome !== 'accepted') throw new Error(res.message || 'The file was not accepted.')
      this.emit('th-uploaded', { paymentFileId: res.payment_file_id })
      this.set({ phase: 'mapping', id: res.payment_file_id })
      for (let i = 0; i < 150; i++) {
        const st = await this.api('GET', `/api/sdk/files/${res.payment_file_id}`)
        if (st.status === 'failed') throw new Error('The file could not be read. Check the layout and try again.')
        if (st.validated) {
          this.emit('th-validated', { status: st })
          return this.set({ phase: 'done', result: st })
        }
        await new Promise((r) => setTimeout(r, 2000))
      }
      throw new Error('Mapping is taking longer than usual. Check the file in TreasuryHub.')
    } catch (e) {
      this.emit('th-error', { message: e.message })
      this.set({ phase: 'error', error: e.message })
    }
  }

  emit(name, detail) { this.dispatchEvent(new CustomEvent(name, { detail, bubbles: true, composed: true })) }
  set(patch) { this.state = { ...this.state, ...patch }; this.render() }

  money(minor) { return (minor / 100).toLocaleString('en-US', { style: 'currency', currency: 'USD' }) }

  esc(s) { return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])) }

  render() {
    const s = this.state
    let body = ''
    if (s.phase === 'idle' || s.phase === 'error') {
      body = `<div class="drop" part="drop" tabindex="0" role="button" aria-label="Choose a payment file">
          <p><strong>Drop a payment file here</strong></p><p class="muted">or click to choose one</p></div>
        <input type="file" accept=".csv,.txt,.xlsx,.json,.xml">
        ${s.error ? `<p class="err" role="alert">${this.esc(s.error)}</p>` : ''}`
    } else if (s.phase === 'uploading' || s.phase === 'mapping') {
      body = `<p>${s.phase === 'uploading' ? 'Uploading' : 'Reading and checking'} ${this.esc(s.file && s.file.name)}…</p>`
    } else if (s.phase === 'done') {
      const r = s.result
      const portal = this.getAttribute('portal-url')
      body = `<div class="row"><span>File</span><span>${this.esc(r.file_name)}</span></div>
        <div class="row"><span>Records</span><span>${r.total_count}</span></div>
        <div class="row"><span>Accepted</span><span>${r.accepted_count}</span></div>
        <div class="row"><span>Rejected</span><span>${r.rejected_count}</span></div>
        <div class="row"><span>Total accepted</span><span>${this.money(r.total_amount_minor)}</span></div>
        ${(r.control_breaks || []).map((c) => `<p class="err">${this.esc(c)}</p>`).join('')}
        <div class="actions">
          ${portal ? `<button data-act="confirm">Review and confirm in TreasuryHub</button>` : ''}
          <button class="secondary" data-act="again">Upload another file</button>
        </div>`
    }
    this.root.innerHTML = `<style>${CSS}</style><div class="box"><h3>Send a payment file</h3>${body}</div>`
    const drop = this.root.querySelector('.drop')
    const input = this.root.querySelector('input[type=file]')
    if (drop && input) {
      drop.addEventListener('click', () => input.click())
      drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') input.click() })
      drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over') })
      drop.addEventListener('dragleave', () => drop.classList.remove('over'))
      drop.addEventListener('drop', (e) => { e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) this.upload(f) })
      input.addEventListener('change', () => { if (input.files[0]) this.upload(input.files[0]) })
    }
    this.root.querySelector('[data-act=again]')?.addEventListener('click', () => this.set({ phase: 'idle', result: null }))
    this.root.querySelector('[data-act=confirm]')?.addEventListener('click', () => {
      window.open(`${this.getAttribute('portal-url').replace(/\/$/, '')}/payables/files/${this.state.id}`, '_blank', 'noopener')
    })
  }
}

if (!customElements.get('treasuryhub-upload')) customElements.define('treasuryhub-upload', TreasuryHubUpload)
export { TreasuryHubUpload }
