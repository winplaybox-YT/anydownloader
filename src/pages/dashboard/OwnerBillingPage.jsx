import React, { useEffect, useRef, useState } from 'react';
import { Link, NavLink, useParams } from 'react-router-dom';
import { amount, billingRequest, button, card, date, field, secondary } from '../../components/billing/api.js';
import useSessionRevision from '../../components/billing/useSessionRevision.js';

const tabs = { plans: 'Plans & prices', users: 'Users & credit grants', payments: 'Payments', voices: 'Voices', audit: 'Audit' };
const newOffer = { id: '', name: '', cadence: 'monthly', active: true, price_inr_minor: 0, price_usd_minor: 0,
  credits: 1, max_res: 720, max_duration: 60, voices_tier: 'standard', product_inr: '', product_usd: '' };

function OfferForm({ record, save, saving }) {
  const submit = event => {
    event.preventDefault();
    const f = new FormData(event.currentTarget);
    const fields = Object.fromEntries(f);
    for (const key of ['price_inr_minor', 'price_usd_minor', 'credits', 'max_res', 'max_duration']) fields[key] = Number(fields[key]);
    save({ ...fields, active: f.has('active') });
  };
  return <form className="space-y-3" onSubmit={submit}>
    <div className="grid gap-3 sm:grid-cols-2">
      <label>ID<input className={field} name="id" defaultValue={record.id} required pattern="v2_[a-z0-9_]{2,45}" readOnly={Boolean(record.version)} /></label>
      <label>Name<input className={field} name="name" defaultValue={record.name} required maxLength={80} /></label>
      <label>Cadence<select className={field} name="cadence" defaultValue={record.cadence}>
        {['monthly', 'yearly', 'pass', 'pack'].map(c => <option key={c} value={c}>{c}</option>)}</select></label>
      <label>Voice tier<select className={field} name="voices_tier" defaultValue={record.voices_tier}>
        <option>standard</option><option>premium</option></select></label>
      {Object.entries({ price_inr_minor: 'INR price (paise)', price_usd_minor: 'USD price (cents)', credits: 'Credits',
        max_res: 'Maximum resolution (p)', max_duration: 'Maximum duration (seconds)' }).map(([key, label]) =>
        <label key={key}>{label}<input type="number" min="1" className={field} name={key} defaultValue={record[key] || ''} required /></label>)}
      {['inr', 'usd'].map(c => <label key={c}>Dodo product ({c.toUpperCase()})<input className={field} name={`product_${c}`} defaultValue={record[`product_${c}`]} /></label>)}
    </div>
    <label className="block"><input type="checkbox" name="active" defaultChecked={record.active} /> Visible in catalogue</label>
    <p className="text-sm text-[var(--text-muted)]">Match the provider price before publishing. Changes apply to new checkouts only.</p>
    <button className={button} disabled={saving}>{saving ? 'Saving…' : 'Save new version'}</button>
  </form>;
}

function UserPlanForm({ row, plans, save, saving }) {
  return <form className="grid gap-3 border-t border-[var(--border)] pt-3 sm:grid-cols-2" onSubmit={event => {
    event.preventDefault();
    const f = new FormData(event.currentTarget);
    const days = f.get('days');
    save({
      action: 'set_plan',
      user: row.id,
      plan: f.get('plan'),
      days: days ? Number(days) : null,
      grant_credits: f.has('grant_credits'),
      reason: f.get('reason'),
    });
  }}>
    <label>Plan<select className={field} name="plan" defaultValue={row.plan} required>
      {plans.map(plan => <option key={plan.id} value={plan.id}>{plan.name} ({plan.id})</option>)}
    </select></label>
    <label>Days<input className={field} name="days" type="number" min="1" max="3650" placeholder="No expiry" /></label>
    <label className="flex items-center gap-2"><input name="grant_credits" type="checkbox" defaultChecked />
      Also add this plan&apos;s credits</label>
    <label className="sm:col-span-2">Reason<input className={field} name="reason" minLength="4" maxLength="180" required /></label>
    <div><button className={button} disabled={saving}>{saving ? 'Saving…' : 'Save plan'}</button></div>
  </form>;
}

export default function OwnerBillingPage() {
  return <OwnerBillingSession key={useSessionRevision()} />;
}

function OwnerBillingSession() {
  const { tab = 'plans' } = useParams();
  const [state, setState] = useState({});
  const [search, setSearch] = useState('');
  const [lookup, setLookup] = useState('');
  const [editing, setEditing] = useState('');
  const [notice, setNotice] = useState('');
  const [saveError, setSaveError] = useState('');
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const path = `/api/admin/billing/${tab}`;
  const query = tab === 'users' ? `?q=${encodeURIComponent(lookup)}` : '';

  useEffect(() => {
    let active = true;
    billingRequest(path + query).then(data => { if (active) setState({ tab, rows: data.rows, plans: data.plans || [] }); })
      .catch(error => { if (active) setState({ tab, error }); });
    return () => { active = false; };
  }, [path, query, tab]);

  async function save(body) {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    setNotice(''); setSaveError('');
    try {
      await billingRequest(path, body);
      const data = await billingRequest(path + query);
      setState({ tab, rows: data.rows, plans: data.plans || [] }); setNotice('Saved.'); setEditing('');
    } catch (error) { setSaveError(error.message); }
    finally { savingRef.current = false; setSaving(false); }
  }

  const ready = state.tab === tab;
  const rows = ready ? state.rows : null;
  const plans = ready ? state.plans || [] : [];
  return <div className="mx-auto max-w-6xl space-y-5 px-4 py-8">
    <header><p className="text-sm font-bold uppercase tracking-wider text-[var(--accent)]">Verified owner</p>
      <h1 className="text-3xl font-black">Billing operations</h1></header>
    <nav className="flex flex-wrap gap-2" aria-label="Owner billing">
      {Object.entries(tabs).map(([id, name]) => <NavLink key={id} className={tab === id ? button : secondary}
        to={`/ovd-admin/billing/${id}`} onClick={() => { setEditing(''); setNotice(''); setSaveError(''); }}>{name}</NavLink>)}
      <Link className={secondary} to="/ovd-admin">Download analytics</Link>
    </nav>
    {ready && state.error && <p role="alert" className={card}>{state.error.message} {state.error.status === 403 &&
      <Link className="underline" to={`/login?return=/ovd-admin/billing/${tab}`}>Open owner sign-in</Link>}</p>}
    {!ready && <p role="status">Loading…</p>}
    {notice && <p role="status">{notice}</p>}
    {saveError && <p role="alert">{saveError}</p>}
    {rows && <>
      {tab === 'plans' && <>
        <button className={secondary} onClick={() => setEditing(editing === 'new' ? '' : 'new')}>Create offer</button>
        {editing === 'new' && <section className={card}><OfferForm record={newOffer} save={save} saving={saving} /></section>}
        {rows.map(row => <section key={row.id} className={`${card} space-y-3`}>
          <div className="flex flex-wrap items-center justify-between gap-2"><div><h2 className="font-bold">{row.name} · {row.cadence}</h2>
            <p>{amount(row.price_inr_minor)} / {amount(row.price_usd_minor, 'USD')} · v{row.version} · {row.active ? 'Visible' : 'Archived'}</p></div>
            <button className={secondary} onClick={() => setEditing(editing === row.id ? '' : row.id)}>Edit offer</button></div>
          {editing === row.id && <OfferForm record={row} save={save} saving={saving} />}
        </section>)}
      </>}
      {tab === 'users' && <>
        <form className="flex flex-wrap gap-2" onSubmit={e => { e.preventDefault(); setLookup(search); }}>
          <label>Find account<input className={field} value={search} onChange={e => setSearch(e.target.value)} /></label><button className={secondary}>Search</button>
        </form>
        <form className={`${card} space-y-3`} onSubmit={e => { e.preventDefault(); const f = new FormData(e.currentTarget);
          save({ user: f.get('user'), amount: Number(f.get('amount')), reason: f.get('reason') }); }}>
          <h2 className="font-bold">Grant credits</h2>
          <label className="block">Email, username or ID<input className={field} name="user" required /></label>
          <label className="block">Credits<input className={field} name="amount" type="number" min="1" max="100000" required /></label>
          <label className="block">Reason<input className={field} name="reason" minLength="4" maxLength="180" required /></label>
          <button className={button} disabled={saving}>{saving ? 'Saving…' : 'Grant credits'}</button>
        </form>
        {rows.map(row => {
          const pass = ['day_pass', 'daypass'].includes((row.plan || '').toLowerCase());
          const until = row.plan_admin_expires_at != null ? row.plan_admin_expires_at : (pass ? row.plan_renews_at : null);
          return <section key={row.id} className={`${card} space-y-3`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p>{row.email} · {row.plan} · {row.credits} credits{until ? ` · until ${date(until)}` : ''}</p>
              <button type="button" className={secondary} onClick={() => setEditing(editing === row.id ? '' : row.id)}>
                {editing === row.id ? 'Cancel' : 'Change plan'}
              </button>
            </div>
            {editing === row.id && <UserPlanForm row={row} plans={plans} save={save} saving={saving} />}
          </section>;
        })}
      </>}
      {tab === 'payments' && rows.map(row => <p key={row.payment_id} className={card}>
        {date(row.created_at)} · {row.plan_id} · {amount(row.amount_minor, row.currency || 'INR')} · {row.status}</p>)}
      {tab === 'voices' && rows.map(row => <form key={row.id} className={`${card} flex flex-wrap items-end gap-3`} onSubmit={e => {
        e.preventDefault(); const f = new FormData(e.currentTarget);
        save({ id: row.id, tier: f.get('tier'), credits: Number(f.get('credits')), enabled: f.has('enabled') });
      }}>
        <div className="grow"><strong>{row.name}</strong><p>{row.lang}</p></div>
        <label>Tier<select className={field} name="tier" defaultValue={row.tier}><option>standard</option><option>premium</option></select></label>
        <label>Credits<input className={field} name="credits" type="number" min="1" max="50" defaultValue={row.credits} /></label>
        <label><input name="enabled" type="checkbox" defaultChecked={row.enabled} /> Enabled</label><button className={secondary}>Save voice</button>
      </form>)}
      {tab === 'audit' && rows.map(row => <p key={row.id} className={card}>{date(row.created_at)} · {row.actor} · {row.action} · {row.target}</p>)}
      {!rows.length && <p>No entries.</p>}
    </>}
  </div>;
}
