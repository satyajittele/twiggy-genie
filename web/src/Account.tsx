// Log in, sign up, and the profile fields that both sign-up and the profile dialog use.
import { useState, type FormEvent } from 'react';
import { api, dietLabel, label, type Meta, type User } from './api.ts';

export interface ProfileForm {
  name: string; city: string; area: string; address: string; diet: string; allergens: string[]; budget: number;
}

export function ProfileFields({ form, meta, onChange }: { form: ProfileForm; meta: Meta; onChange: (form: ProfileForm) => void }) {
  const set = (change: Partial<ProfileForm>) => onChange({ ...form, ...change });
  const [other, setOther] = useState(form.allergens.filter((a) => !meta.allergens.includes(a)).map(label).join(', '));
  const tracked = form.allergens.filter((a) => meta.allergens.includes(a));
  const split = (text: string) => text.split(',').map((a) => a.trim()).filter(Boolean);

  return (
    <>
      <label>Name<input required maxLength={60} autoComplete="name" value={form.name} onChange={(e) => set({ name: e.target.value })} /></label>
      <div className="row">
        <label>City
          <select value={form.city} onChange={(e) => set({ city: e.target.value, area: meta.areas[e.target.value]![0]!.name })}>
            {Object.keys(meta.areas).map((city) => <option key={city}>{city}</option>)}
          </select>
        </label>
        <label>Area
          <select value={form.area} onChange={(e) => set({ area: e.target.value })}>
            {meta.areas[form.city]!.map((area) => <option key={area.name}>{area.name}</option>)}
          </select>
        </label>
      </div>
      <label>House and street<input required minLength={3} maxLength={120} autoComplete="street-address" value={form.address} onChange={(e) => set({ address: e.target.value })} /></label>
      <div className="row">
        <label>Diet
          <select value={form.diet} onChange={(e) => set({ diet: e.target.value })}>
            {['veg', 'nonveg', 'jain', 'eggetarian'].map((diet) => <option key={diet} value={diet}>{dietLabel[diet]}</option>)}
          </select>
        </label>
        <label>Usual budget (₹)<input type="number" required min={50} max={100000} value={form.budget || ''} onChange={(e) => set({ budget: Number(e.target.value) })} /></label>
      </div>
      <fieldset>
        <legend>Allergens. Genie will never add a dish that contains one.</legend>
        <div className="chips">
          {meta.allergens.map((allergen) => (
            <label key={allergen} className="chip">
              <input type="checkbox" checked={tracked.includes(allergen)} onChange={(e) => set({
                allergens: e.target.checked ? [...form.allergens, allergen] : form.allergens.filter((a) => a !== allergen),
              })} />
              {label(allergen)}
            </label>
          ))}
        </div>
        <label>Other allergens<input placeholder="For example: fish, sesame" value={other} onChange={(e) => {
          setOther(e.target.value);
          set({ allergens: [...tracked, ...split(e.target.value)] });
        }} /></label>
      </fieldset>
    </>
  );
}

export function Account({ meta, onUser }: { meta: Meta; onUser: (user: User) => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [profile, setProfile] = useState<ProfileForm>({
    name: '', city: 'Bengaluru', area: meta.areas.Bengaluru![0]!.name, address: '', diet: 'veg', allergens: [], budget: 500,
  });

  const enter = async (path: string, body: object) => {
    setBusy(true);
    setError('');
    try {
      onUser((await api(path, 'POST', body)).user);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void (mode === 'login'
      ? enter('/auth/login', { email, password })
      : enter('/auth/signup', { email, password, ...profile }));
  };

  return (
    <main className="account">
      <section className="account-intro">
        <p className="wordmark">Twiggy</p>
        <h1>Say what you feel like eating. Genie does the rest.</h1>
        <p>It knows your diet, your allergies and your budget, and never orders before you say yes.</p>
        <blockquote>“Something spicy under ₹300 in 30 minutes, no peanuts.”</blockquote>
        <blockquote>“Mujhe kuch halka chahiye, jaldi.”</blockquote>
      </section>
      <form className="card" onSubmit={submit}>
        <h2>{mode === 'login' ? 'Log in' : 'Create your account'}</h2>
        <label>Email<input type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} /></label>
        <label>Password<input type="password" required minLength={mode === 'signup' ? 8 : 1} value={password}
          autoComplete={mode === 'login' ? 'current-password' : 'new-password'} onChange={(e) => setPassword(e.target.value)} /></label>
        {mode === 'signup' && <ProfileFields form={profile} meta={meta} onChange={setProfile} />}
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{mode === 'login' ? 'Log in' : 'Create account'}</button>
        <button type="button" className="link" onClick={() => { setMode(mode === 'login' ? 'signup' : 'login'); setError(''); }}>
          {mode === 'login' ? 'New here? Create an account' : 'Already have an account? Log in'}
        </button>
        {mode === 'login' && (
          <button type="button" className="secondary" disabled={busy}
            onClick={() => enter('/auth/login', { email: 'demo@twiggy.test', password: 'twiggy-demo' })}>
            Try the demo account
          </button>
        )}
      </form>
    </main>
  );
}
