import { useState, useEffect, useCallback, useRef, Fragment } from 'react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine, ResponsiveContainer,
} from 'recharts'
import {
  getCashflowProjection,
  getCashflowEntries,
  createCashflowEntry,
  updateCashflowEntry,
  deleteCashflowEntry,
  refreshCashflowBalances,
  setCashflowOverride,
  clearCashflowOverride,
  saveCashflowSettings,
  updatePromoPlan,
} from '../api/client'
import CashflowEntryModal from './CashflowEntryModal'
import RecurringSuggestionsModal from './RecurringSuggestionsModal'

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------

const fmt = (n) =>
  n == null ? '—' : n.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })

const fmtFull = (n) =>
  n == null ? '—' : n.toLocaleString('en-US', { style: 'currency', currency: 'USD' })

const fmtDate = (d) => {
  if (!d) return ''
  const [y, m, day] = String(d).split('-')
  return `${parseInt(m)}/${parseInt(day)}/${y.slice(2)}`
}

const fmtShort = (d) => {
  if (!d) return ''
  const [, m, day] = String(d).split('-')
  return `${parseInt(m)}/${parseInt(day)}`
}

const monthLabel = (d) => {
  const [y, m] = String(d).split('-')
  return new Date(parseInt(y), parseInt(m) - 1, 1).toLocaleDateString('en-US', { month: 'long', year: 'numeric' })
}

const STALE_BALANCE_HOURS = 12

const WINDOW_OPTIONS = [
  { days: 30, label: '1 mo' },
  { days: 90, label: '3 mo' },
  { days: 180, label: '6 mo' },
  { days: 365, label: '12 mo' },
]

const RECURRENCE_LABEL = {
  weekly: 'weekly', biweekly: 'every 2 wks', semimonthly: 'twice a month', monthly: 'monthly',
  bimonthly: 'every 2 mo', quarterly: 'quarterly', yearly: 'yearly',
}

const card = { border: '1px solid #e5e7eb', borderRadius: 8, padding: '12px 14px', background: '#fff', flex: '1 1 180px', minWidth: 0 }
const cardLabel = { fontSize: 11, fontWeight: 700, color: '#6b7280', textTransform: 'uppercase', letterSpacing: '0.04em' }
const cardValue = { fontSize: 20, fontWeight: 700, marginTop: 4 }
const cardSub = { fontSize: 12, color: '#888', marginTop: 2 }
const linkBtn = { background: 'none', border: 'none', cursor: 'pointer', color: '#6366f1', fontSize: 12, fontWeight: 600, padding: '2px 6px' }
const thStyle = { textAlign: 'left', padding: '8px 10px', fontSize: 12, fontWeight: 700, color: '#6b7280', textTransform: 'uppercase', letterSpacing: '0.04em' }
const tdStyle = { padding: '8px 10px', verticalAlign: 'middle' }
const labelStyle = { display: 'block', fontSize: 12, fontWeight: 600, color: '#555', marginBottom: 6 }
const inputStyle = { width: '100%', padding: '8px 10px', border: '1px solid #e5e7eb', borderRadius: 6, fontSize: 13, boxSizing: 'border-box' }

function StatusPill({ row }) {
  let text, bg, color
  if (row.overdue) { text = 'Not posted yet'; bg = '#fef2f2'; color = '#b91c1c' }
  else if (row.source_type === 'promo') {
    text = row.payoff_plan === 'rollover' ? 'Promo rollover' : 'Promo payoff'; bg = '#ede9fe'; color = '#6d28d9'
  }
  else if (row.status === 'forecast') { text = 'Forecast'; bg = '#fffbeb'; color = '#b45309' }
  else { text = 'Confirmed'; bg = '#f0fdf4'; color = '#15803d' }
  return (
    <span style={{ background: bg, color, borderRadius: 10, padding: '2px 8px', fontSize: 11, fontWeight: 600, whiteSpace: 'nowrap' }}>
      {text}
    </span>
  )
}

function ChartTooltip({ active, payload }) {
  if (!active || !payload?.length) return null
  const d = payload[0].payload
  return (
    <div style={{ background: '#fff', border: '1px solid #e5e7eb', borderRadius: 8, padding: '10px 14px', fontSize: 13, maxWidth: 260 }}>
      <div style={{ fontWeight: 700, marginBottom: 4 }}>{fmtDate(d.date)}</div>
      <div style={{ color: '#6366f1' }}>Balance: {fmt(d.balance)}</div>
      {d.items.map((it, i) => (
        <div key={i} style={{ color: it.amount >= 0 ? '#16a34a' : '#dc2626', marginTop: 2 }}>
          {it.name}: {fmtFull(it.amount)}
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Modals
// ---------------------------------------------------------------------------

function OccurrenceModal({ row, onClose, onDone }) {
  const isIncome = row.amount >= 0
  const [amountRaw, setAmountRaw] = useState(String(Math.abs(row.amount)))
  const [date, setDate] = useState(row.date)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)

  const run = async (fn) => {
    setSaving(true)
    setError(null)
    try {
      await fn()
      onDone()
      onClose()
    } catch (e) {
      setError(e.message)
    } finally {
      setSaving(false)
    }
  }

  const base = { source_key: row.source_key, occurrence_date: row.scheduled_date }
  const amount = () => {
    const a = parseFloat(amountRaw)
    if (isNaN(a) || a < 0) throw new Error('Amount must be a positive number')
    return isIncome ? a : -a
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 420 }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
          <h2 style={{ fontSize: 16, fontWeight: 700, margin: 0 }}>{row.name}</h2>
          <button onClick={onClose} style={{ background: 'none', border: 'none', fontSize: 20, cursor: 'pointer', color: '#888' }}>×</button>
        </div>
        <div style={{ fontSize: 12, color: '#888', marginBottom: 16 }}>
          Scheduled {fmtDate(row.scheduled_date)} · <StatusPill row={row} />
          {row.notes && <div style={{ marginTop: 4 }}>{row.notes}</div>}
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div>
            <label style={labelStyle}>{isIncome ? 'Amount coming in' : 'Amount going out'}</label>
            <input type="number" min="0" step="0.01" value={amountRaw} onChange={(e) => setAmountRaw(e.target.value)} style={inputStyle} autoFocus />
          </div>
          <div>
            <label style={labelStyle}>Date</label>
            <input type="date" value={date} onChange={(e) => setDate(e.target.value)} style={inputStyle} />
          </div>

          {error && (
            <div style={{ background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 8, padding: 10, fontSize: 13, color: '#991b1b' }}>{error}</div>
          )}

          <button
            disabled={saving}
            onClick={() => run(() => setCashflowOverride({
              ...base, status: 'confirmed', amount: amount(), date: date !== row.scheduled_date ? date : null,
            }))}
            style={{ padding: '9px 0', borderRadius: 6, border: 'none', cursor: 'pointer', fontWeight: 700, fontSize: 14, background: '#6366f1', color: '#fff' }}
          >
            Confirm this amount{row.recurrence ? ' (this one only)' : ''}
          </button>
          <div style={{ display: 'flex', gap: 8 }}>
            <button
              disabled={saving}
              onClick={() => run(() => setCashflowOverride({ ...base, status: 'posted', amount: amount() }))}
              style={{ flex: 1, padding: '8px 0', background: '#f0fdf4', border: '1px solid #bbf7d0', color: '#15803d', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
              title="It already came out of / went into checking"
            >
              Already paid
            </button>
            <button
              disabled={saving}
              onClick={() => run(() => setCashflowOverride({ ...base, status: 'skipped' }))}
              style={{ flex: 1, padding: '8px 0', background: '#fff', border: '1px solid #e5e7eb', color: '#555', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
              title="Won't happen this time"
            >
              Skip this one
            </button>
          </div>
          {row.overridden && (
            <button
              disabled={saving}
              onClick={() => run(() => clearCashflowOverride(row.source_key, row.scheduled_date))}
              style={{ ...linkBtn, color: '#888', alignSelf: 'center' }}
            >
              Undo changes to this occurrence
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

function PromoPlanModal({ row, onClose, onDone }) {
  const promoId = row.source_id
  const [plan, setPlan] = useState(row.payoff_plan || 'checking')
  const [date, setDate] = useState(row.date)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)

  const save = async () => {
    setSaving(true)
    setError(null)
    try {
      await updatePromoPlan(promoId, { payoff_plan: plan, payoff_date: date || null })
      onDone()
      onClose()
    } catch (e) {
      setError(e.message)
    } finally {
      setSaving(false)
    }
  }

  const option = (value, title, sub) => (
    <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', cursor: 'pointer', padding: '8px 10px', border: `1px solid ${plan === value ? '#a5b4fc' : '#e5e7eb'}`, borderRadius: 6, background: plan === value ? '#eef2ff' : '#fff' }}>
      <input type="radio" checked={plan === value} onChange={() => setPlan(value)} style={{ marginTop: 2 }} />
      <span>
        <div style={{ fontSize: 13, fontWeight: 600 }}>{title}</div>
        <div style={{ fontSize: 12, color: '#888' }}>{sub}</div>
      </span>
    </label>
  )

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 440 }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
          <h2 style={{ fontSize: 16, fontWeight: 700, margin: 0 }}>Promo payoff plan</h2>
          <button onClick={onClose} style={{ background: 'none', border: 'none', fontSize: 20, cursor: 'pointer', color: '#888' }}>×</button>
        </div>
        <div style={{ fontSize: 13, color: '#555', marginBottom: 16 }}>
          {row.name}<br />
          <span style={{ color: '#888' }}>{fmtFull(row.promo_amount)} · 0% ends {fmtDate(row.promo_end_date)}</span>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {option('checking', 'Pay off from checking', 'Lump sum comes out of BofA Checking on the date below')}
          {option('rollover', 'Roll over to another promo', 'No hit to checking — add the new promo on the Credit Cards tab')}
          {plan === 'checking' && (
            <div>
              <label style={labelStyle}>Payoff date</label>
              <input type="date" value={date} max={row.promo_end_date} onChange={(e) => setDate(e.target.value)} style={inputStyle} />
            </div>
          )}
          {error && <div style={{ fontSize: 13, color: '#991b1b' }}>{error}</div>}
          <button
            onClick={save}
            disabled={saving}
            style={{ padding: '9px 0', borderRadius: 6, border: 'none', cursor: 'pointer', fontWeight: 700, fontSize: 14, background: '#6366f1', color: '#fff' }}
          >
            {saving ? 'Saving…' : 'Save plan'}
          </button>
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Main tab
// ---------------------------------------------------------------------------

export default function CashflowTab() {
  const [projection, setProjection] = useState(null)
  const [entries, setEntries] = useState([])
  const [days, setDays] = useState(180)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [modal, setModal] = useState(null)        // null | 'add' | entry-object
  const [occModal, setOccModal] = useState(null)  // projected row being edited
  const [promoModal, setPromoModal] = useState(null)
  const [showImport, setShowImport] = useState(false)
  const [showPosted, setShowPosted] = useState(false)
  const [showTemplates, setShowTemplates] = useState(false)
  const [editingCushion, setEditingCushion] = useState(false)
  const [cushionRaw, setCushionRaw] = useState('')
  const [deletingId, setDeletingId] = useState(null)
  const [error, setError] = useState(null)
  const autoRefreshed = useRef(false)

  const load = useCallback(async ({ quiet = false } = {}) => {
    if (!quiet) setLoading(true)
    setError(null)
    try {
      const [proj, ents] = await Promise.all([getCashflowProjection(days), getCashflowEntries()])
      setProjection(proj)
      setEntries(ents)
      return proj
    } catch (e) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }, [days])

  const handleRefreshBalance = useCallback(async () => {
    setRefreshing(true)
    try {
      await refreshCashflowBalances()
      await load({ quiet: true })
    } catch (e) {
      setError(e.message)
    } finally {
      setRefreshing(false)
    }
  }, [load])

  useEffect(() => {
    load().then((proj) => {
      // Pull a fresh balance once per visit if the stored one is stale
      if (!proj || autoRefreshed.current) return
      autoRefreshed.current = true
      const asOf = proj.balance_as_of ? new Date(proj.balance_as_of) : null
      if (!asOf || (Date.now() - asOf.getTime()) / 36e5 > STALE_BALANCE_HOURS) handleRefreshBalance()
    })
  }, [load, handleRefreshBalance])

  const reload = () => load({ quiet: true })

  const handleSaveEntry = async (body) => {
    if (modal && modal !== 'add') await updateCashflowEntry(modal.id, body)
    else await createCashflowEntry(body)
    await reload()
  }

  const handleDelete = async (id) => {
    if (!confirm('Delete this scheduled item and all its future occurrences?')) return
    setDeletingId(id)
    try {
      await deleteCashflowEntry(id)
      await reload()
    } finally {
      setDeletingId(null)
    }
  }

  const quickAction = async (row, status) => {
    try {
      await setCashflowOverride({
        source_key: row.source_key,
        occurrence_date: row.scheduled_date,
        status,
        amount: status === 'posted' ? row.amount : null,
      })
      await reload()
    } catch (e) {
      setError(e.message)
    }
  }

  const saveCushion = async () => {
    const v = parseFloat(cushionRaw)
    if (isNaN(v) || v < 0) return
    await saveCashflowSettings({ cushion: v })
    setEditingCushion(false)
    await reload()
  }

  const openRow = (row) => (row.source_type === 'promo' ? setPromoModal(row) : setOccModal(row))

  // -------------------------------------------------------------------------
  // Derived data
  // -------------------------------------------------------------------------

  const rows = projection?.entries ?? []
  const cushion = projection?.cushion ?? 0

  // One chart point per day that has activity, starting with today's balance
  const chartData = []
  if (projection) {
    chartData.push({ date: projection.today, balance: projection.starting_balance, items: [] })
    for (const r of rows) {
      const last = chartData[chartData.length - 1]
      if (last.date === r.projected_date) {
        last.balance = r.running_balance
        last.items.push(r)
      } else {
        chartData.push({ date: r.projected_date, balance: r.running_balance, items: [r] })
      }
    }
  }
  const minBalance = chartData.length ? Math.min(...chartData.map((d) => d.balance)) : 0
  const promoRows = rows.filter((r) => r.source_type === 'promo')
  const nextPromo = promoRows.find((r) => r.payoff_plan !== 'rollover')
  const checking = projection?.balance_accounts ?? []

  return (
    <div>
      {modal && (
        <CashflowEntryModal entry={modal === 'add' ? null : modal} onClose={() => setModal(null)} onSave={handleSaveEntry} />
      )}
      {occModal && <OccurrenceModal row={occModal} onClose={() => setOccModal(null)} onDone={reload} />}
      {promoModal && <PromoPlanModal row={promoModal} onClose={() => setPromoModal(null)} onDone={reload} />}
      {showImport && <RecurringSuggestionsModal onClose={() => setShowImport(false)} onImported={reload} />}

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ fontSize: 16, fontWeight: 700, margin: 0 }}>Cashflow</h2>
          {projection && (
            <div style={{ fontSize: 12, color: '#888', marginTop: 4 }}>
              {checking.length === 0 ? (
                <span style={{ color: '#f59e0b' }}>No checking account linked — the projection starts from $0.</span>
              ) : (
                <>
                  {checking.map((a) => `${a.name}${a.mask ? ` ····${a.mask}` : ''}`).join(' + ')}
                  {': '}<strong style={{ color: '#111' }}>{fmtFull(projection.starting_balance)}</strong>
                  {projection.balance_as_of && (
                    <span style={{ color: '#aaa' }}>
                      {' · as of '}{new Date(projection.balance_as_of).toLocaleString('en-US', { month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' })}
                    </span>
                  )}
                </>
              )}
            </div>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', borderRadius: 6, overflow: 'hidden', border: '1px solid #e5e7eb' }}>
            {WINDOW_OPTIONS.map((opt) => (
              <button
                key={opt.days}
                onClick={() => setDays(opt.days)}
                style={{
                  padding: '6px 12px', border: 'none', cursor: 'pointer', fontSize: 12, fontWeight: 600,
                  background: days === opt.days ? '#6366f1' : '#fff',
                  color: days === opt.days ? '#fff' : '#555',
                  borderRight: '1px solid #e5e7eb',
                }}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <button
            onClick={handleRefreshBalance}
            disabled={refreshing}
            style={{ padding: '7px 14px', background: '#fff', border: '1px solid #6366f1', color: '#6366f1', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
          >
            {refreshing ? 'Refreshing…' : 'Refresh Balance'}
          </button>
          <button
            onClick={() => setModal('add')}
            style={{ padding: '7px 14px', background: '#6366f1', color: '#fff', border: 'none', borderRadius: 6, cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
          >
            + Add Item
          </button>
        </div>
      </div>

      {error && (
        <div style={{ background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 8, padding: 12, fontSize: 13, color: '#991b1b', marginBottom: 16 }}>
          {error}
        </div>
      )}

      {loading || !projection ? (
        <div style={{ textAlign: 'center', padding: 40, color: '#888', fontSize: 14 }}>Loading…</div>
      ) : (
        <>
          {/* Data freshness warnings */}
          {projection.data_warnings?.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 16 }}>
              {projection.data_warnings.map((w) => (
                <div key={w.kind} style={{
                  borderRadius: 8, padding: '10px 12px', fontSize: 13,
                  background: w.severity === 'error' ? '#fef2f2' : '#fffbeb',
                  border: `1px solid ${w.severity === 'error' ? '#fecaca' : '#fde68a'}`,
                  color: w.severity === 'error' ? '#991b1b' : '#92400e',
                }}>
                  <strong>{w.severity === 'error' ? 'Projection is unreliable: ' : 'Heads up: '}</strong>{w.message}
                </div>
              ))}
            </div>
          )}

          {/* Summary cards */}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginBottom: 20 }}>
            <div style={card}>
              <div style={cardLabel}>Lowest balance</div>
              <div style={{ ...cardValue, color: projection.low_point.balance < 0 ? '#dc2626' : projection.low_point.balance < cushion ? '#b45309' : '#111' }}>
                {fmt(projection.low_point.balance)}
              </div>
              <div style={cardSub}>on {fmtDate(projection.low_point.date)}</div>
            </div>

            <div style={card}>
              <div style={{ ...cardLabel, display: 'flex', justifyContent: 'space-between' }}>
                <span>Cushion</span>
                {!editingCushion && (
                  <button style={{ ...linkBtn, padding: 0 }} onClick={() => { setCushionRaw(String(cushion)); setEditingCushion(true) }}>Edit</button>
                )}
              </div>
              {editingCushion ? (
                <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
                  <input type="number" min="0" step="100" value={cushionRaw} onChange={(e) => setCushionRaw(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && saveCushion()} style={{ ...inputStyle, padding: '5px 8px' }} autoFocus />
                  <button onClick={saveCushion} style={{ ...linkBtn, border: '1px solid #c7d2fe', borderRadius: 6 }}>Save</button>
                </div>
              ) : (
                <>
                  <div style={cardValue}>{fmt(cushion)}</div>
                  <div style={{ ...cardSub, color: projection.first_below_cushion ? '#b45309' : '#15803d' }}>
                    {projection.first_below_cushion
                      ? `Drops below on ${fmtDate(projection.first_below_cushion.date)}`
                      : 'Stays above it the whole time'}
                  </div>
                </>
              )}
            </div>

            <div style={card}>
              <div style={cardLabel}>Next promo payoff</div>
              {nextPromo ? (
                <>
                  <div style={cardValue}>{fmt(-nextPromo.amount)}</div>
                  <div style={cardSub}>
                    {fmtDate(nextPromo.date)} · balance after {fmt(nextPromo.running_balance)}
                  </div>
                </>
              ) : (
                <>
                  <div style={{ ...cardValue, color: '#888' }}>None</div>
                  <div style={cardSub}>in this window</div>
                </>
              )}
            </div>

            <div style={card}>
              <div style={cardLabel}>To confirm</div>
              <div style={{ ...cardValue, color: projection.to_confirm_count ? '#b45309' : '#111' }}>{projection.to_confirm_count}</div>
              <div style={cardSub}>forecasts in the next 30 days</div>
            </div>
          </div>

          {/* Chart */}
          {chartData.length > 1 && (
            <div style={{ marginBottom: 24 }}>
              <ResponsiveContainer width="100%" height={240}>
                <LineChart data={chartData} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
                  <XAxis dataKey="date" tickFormatter={fmtShort} tick={{ fontSize: 11 }} interval="preserveStartEnd" />
                  <YAxis tickFormatter={(v) => `$${(v / 1000).toFixed(0)}k`} tick={{ fontSize: 11 }} width={52} />
                  <Tooltip content={<ChartTooltip />} />
                  {cushion > 0 && <ReferenceLine y={cushion} stroke="#f59e0b" strokeDasharray="4 3" label={{ value: 'cushion', position: 'insideTopRight', fontSize: 10, fill: '#b45309' }} />}
                  {minBalance < 0 && <ReferenceLine y={0} stroke="#ef4444" strokeDasharray="4 2" />}
                  {promoRows.map((p) => (
                    <ReferenceLine key={p.key} x={p.projected_date} stroke="#a78bfa" strokeDasharray="2 3" />
                  ))}
                  <Line type="stepAfter" dataKey="balance" stroke="#6366f1" strokeWidth={2} dot={false} activeDot={{ r: 4 }} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}

          {/* Needs attention */}
          {projection.needs_attention.length > 0 && (
            <div style={{ border: '1px solid #fecaca', background: '#fffafa', borderRadius: 8, padding: '10px 12px', marginBottom: 24 }}>
              <div style={{ fontSize: 13, fontWeight: 700, color: '#991b1b', marginBottom: 6 }}>
                Scheduled but not seen in checking yet ({projection.needs_attention.length})
              </div>
              <div style={{ fontSize: 12, color: '#888', marginBottom: 8 }}>
                These are still counted as happening today. Mark them paid if they already went through, or skip them if they won't happen.
              </div>
              {projection.needs_attention.map((r) => (
                <div key={r.key} style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', padding: '6px 0', borderTop: '1px solid #fde2e2', fontSize: 13 }}>
                  <span style={{ flex: '1 1 160px' }}>{r.name}</span>
                  <span style={{ color: '#888' }}>{fmtDate(r.scheduled_date)}</span>
                  <span style={{ fontWeight: 600, color: r.amount >= 0 ? '#16a34a' : '#dc2626' }}>{fmtFull(r.amount)}</span>
                  <span style={{ marginLeft: 'auto', display: 'flex', gap: 2 }}>
                    <button style={linkBtn} onClick={() => quickAction(r, 'posted')}>Mark paid</button>
                    <button style={linkBtn} onClick={() => quickAction(r, 'skipped')}>Skip</button>
                    <button style={linkBtn} onClick={() => openRow(r)}>Edit</button>
                  </span>
                </div>
              ))}
            </div>
          )}

          {/* Projection table */}
          <div style={{ marginBottom: 24 }}>
            <h3 style={{ fontSize: 14, fontWeight: 700, marginBottom: 10, color: '#374151' }}>Upcoming</h3>
            {rows.length === 0 ? (
              <div style={{ textAlign: 'center', padding: '32px 0', color: '#888', fontSize: 14 }}>
                Nothing scheduled — add your paychecks and bills with "+ Add Item", or{' '}
                <button style={linkBtn} onClick={() => setShowImport(true)}>import them from your checking history</button>.
              </div>
            ) : (
              <div style={{ overflowX: 'auto', WebkitOverflowScrolling: 'touch' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, minWidth: 560 }}>
                  <thead>
                    <tr style={{ borderBottom: '2px solid #e5e7eb' }}>
                      <th style={thStyle}>Date</th>
                      <th style={thStyle}>Item</th>
                      <th style={thStyle}>Status</th>
                      <th style={{ ...thStyle, textAlign: 'right' }}>Amount</th>
                      <th style={{ ...thStyle, textAlign: 'right' }}>Balance</th>
                      <th style={thStyle}></th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr style={{ borderBottom: '1px solid #f3f4f6', background: '#fafafa' }}>
                      <td style={tdStyle}>Today</td>
                      <td style={{ ...tdStyle, fontWeight: 600, color: '#555' }}>Current balance</td>
                      <td style={tdStyle}></td>
                      <td style={tdStyle}></td>
                      <td style={{ ...tdStyle, textAlign: 'right', fontWeight: 700 }}>{fmt(projection.starting_balance)}</td>
                      <td style={tdStyle}></td>
                    </tr>
                    {rows.map((r, i) => {
                      const newMonth = i === 0 || r.projected_date.slice(0, 7) !== rows[i - 1].projected_date.slice(0, 7)
                      const below = r.running_balance < 0 ? 'neg' : r.running_balance < cushion ? 'low' : null
                      return (
                        <Fragment key={r.key}>
                          {newMonth && (
                            <tr>
                              <td colSpan={6} style={{ padding: '14px 10px 4px', fontSize: 12, fontWeight: 700, color: '#6366f1' }}>
                                {monthLabel(r.projected_date)}
                              </td>
                            </tr>
                          )}
                          <tr style={{
                            borderBottom: '1px solid #f3f4f6',
                            background: below === 'neg' ? '#fef2f2' : below === 'low' ? '#fffbeb' : undefined,
                          }}>
                            <td style={{ ...tdStyle, whiteSpace: 'nowrap', color: '#555' }}>
                              {fmtShort(r.projected_date)}
                              {r.date !== r.scheduled_date && !r.overdue && (
                                <span style={{ color: '#aaa', fontSize: 11 }} title={`Scheduled ${fmtDate(r.scheduled_date)}`}> *</span>
                              )}
                            </td>
                            <td style={tdStyle}>
                              <div style={{ fontWeight: r.source_type === 'promo' ? 600 : 500 }}>{r.name}</div>
                              {(r.notes || r.recurrence) && (
                                <div style={{ fontSize: 11, color: '#999' }}>
                                  {[r.recurrence && RECURRENCE_LABEL[r.recurrence], r.notes].filter(Boolean).join(' · ')}
                                </div>
                              )}
                            </td>
                            <td style={tdStyle}><StatusPill row={r} /></td>
                            <td style={{ ...tdStyle, textAlign: 'right', fontWeight: 600, whiteSpace: 'nowrap', color: r.amount > 0 ? '#16a34a' : r.amount < 0 ? '#dc2626' : '#888' }}>
                              {r.amount > 0 ? '+' : ''}{fmtFull(r.amount)}
                            </td>
                            <td style={{ ...tdStyle, textAlign: 'right', fontWeight: 700, whiteSpace: 'nowrap', color: below === 'neg' ? '#dc2626' : below === 'low' ? '#b45309' : '#111' }}>
                              {fmt(r.running_balance)}
                            </td>
                            <td style={{ ...tdStyle, whiteSpace: 'nowrap', textAlign: 'right' }}>
                              {r.source_type === 'promo' ? (
                                <button style={linkBtn} onClick={() => openRow(r)}>Plan</button>
                              ) : (
                                <>
                                  <button style={linkBtn} onClick={() => openRow(r)}>{r.status === 'forecast' ? 'Confirm' : 'Edit'}</button>
                                  <button style={{ ...linkBtn, color: '#9ca3af' }} onClick={() => quickAction(r, 'skipped')}>Skip</button>
                                </>
                              )}
                            </td>
                          </tr>
                        </Fragment>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Recently posted + skipped */}
          {(projection.posted.length > 0 || projection.skipped.length > 0) && (
            <div style={{ marginBottom: 24 }}>
              <button onClick={() => setShowPosted((v) => !v)} style={{ ...linkBtn, padding: 0, fontSize: 13 }}>
                {showPosted ? '▾' : '▸'} Recently posted ({projection.posted.length}){projection.skipped.length > 0 ? ` · skipped (${projection.skipped.length})` : ''}
              </button>
              {showPosted && (
                <div style={{ marginTop: 8, border: '1px solid #e5e7eb', borderRadius: 8, overflow: 'hidden' }}>
                  {[...projection.posted, ...projection.skipped].map((r, idx) => (
                    <div key={r.key} style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', padding: '8px 12px', fontSize: 13, borderTop: idx ? '1px solid #f3f4f6' : 'none', color: r.status === 'skipped' ? '#aaa' : undefined }}>
                      <span style={{ flex: '1 1 160px' }}>{r.name}</span>
                      <span style={{ color: '#888' }}>{fmtDate(r.posted_transaction?.date ?? r.date)}</span>
                      <span style={{ fontWeight: 600 }}>
                        {fmtFull(r.posted_transaction?.amount ?? r.amount)}
                        {r.posted_transaction && Math.abs(r.posted_transaction.amount - r.amount) >= 1 && (
                          <span style={{ color: '#aaa', fontWeight: 400 }}> (expected {fmtFull(r.amount)})</span>
                        )}
                      </span>
                      <span style={{ fontSize: 11, color: '#888' }}>
                        {r.status === 'skipped' ? 'skipped' : r.posted_transaction ? (r.posted_transaction.pending ? 'pending in checking' : 'matched in checking') : 'marked paid'}
                      </span>
                      {r.overridden && (
                        <button style={{ ...linkBtn, color: '#888' }} onClick={() => clearCashflowOverride(r.source_key, r.scheduled_date).then(reload)}>Undo</button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Scheduled items (templates) */}
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <button onClick={() => setShowTemplates((v) => !v)} style={{ ...linkBtn, padding: 0, fontSize: 13 }}>
                {showTemplates ? '▾' : '▸'} Paychecks &amp; bills ({entries.length})
              </button>
              <button onClick={() => setShowImport(true)} style={{ ...linkBtn, color: '#10b981' }}>Find recurring items in checking</button>
            </div>
            <div style={{ fontSize: 12, color: '#999', marginTop: 4 }}>
              Card payments come from each card's autopay settings and promo payoffs from its promo balances, both on the Credit Cards tab.
            </div>
            {showTemplates && (
              <div style={{ marginTop: 8, border: '1px solid #e5e7eb', borderRadius: 8, overflow: 'hidden' }}>
                {entries.length === 0 && <div style={{ padding: 16, fontSize: 13, color: '#888' }}>No items yet.</div>}
                {entries.map((e, idx) => (
                  <div key={e.id} style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '6px 12px', padding: '10px 12px', fontSize: 13, borderTop: idx ? '1px solid #f3f4f6' : 'none' }}>
                    <div style={{ flex: '1 1 160px', minWidth: 0 }}>
                      <div style={{ fontWeight: 500 }}>
                        {e.name}
                        {e.is_estimate && <span style={{ marginLeft: 6, fontSize: 10, color: '#b45309', background: '#fffbeb', borderRadius: 10, padding: '1px 6px' }}>varies</span>}
                      </div>
                      <div style={{ fontSize: 11, color: '#888', marginTop: 2 }}>
                        {[e.match_text && `matches "${e.match_text}"`, e.notes].filter(Boolean).join(' · ')}
                      </div>
                    </div>
                    <span style={{ color: '#888', whiteSpace: 'nowrap' }}>{fmtDate(e.date)}</span>
                    <span style={{ fontWeight: 600, whiteSpace: 'nowrap', color: e.amount >= 0 ? '#16a34a' : '#dc2626' }}>
                      {e.amount >= 0 ? '+' : ''}{fmtFull(e.amount)}
                    </span>
                    <span style={{ background: '#f3f4f6', borderRadius: 12, padding: '2px 8px', fontSize: 11, whiteSpace: 'nowrap' }}>
                      {e.is_recurring && e.recurrence
                        ? `${RECURRENCE_LABEL[e.recurrence] ?? e.recurrence}${e.recurrence_end_date ? ` until ${fmtDate(e.recurrence_end_date)}` : ''}`
                        : 'one-time'}
                    </span>
                    <div style={{ display: 'flex', gap: 4, marginLeft: 'auto' }}>
                      <button onClick={() => setModal(e)} style={linkBtn}>Edit</button>
                      <button onClick={() => handleDelete(e.id)} disabled={deletingId === e.id} style={{ ...linkBtn, color: '#ef4444' }}>
                        {deletingId === e.id ? '…' : 'Delete'}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
}
