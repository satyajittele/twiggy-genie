import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Account } from './Account.tsx';
import { api, type Meta, type User } from './api.ts';
import { GroupPage } from './GroupPage.tsx';
import { Shop } from './Shop.tsx';
import './styles.css';

function App() {
  const [meta, setMeta] = useState<Meta>();
  const [user, setUser] = useState<User | null>();
  const [error, setError] = useState('');

  useEffect(() => {
    api<Meta>('/meta').then(setMeta).catch((e) => setError(e.message));
    api('/me').then((r) => setUser(r.user)).catch(() => setUser(null));
  }, []);

  if (error) return <p className="page-message">{error}</p>;
  if (!meta || user === undefined) return <p className="page-message">Loading Twiggy…</p>;
  return user
    ? <Shop user={user} meta={meta} onUser={setUser} />
    : <Account meta={meta} onUser={setUser} />;
}

const groupCode = /^\/g\/([\w-]+)$/.exec(location.pathname)?.[1];
createRoot(document.getElementById('root')!).render(groupCode ? <GroupPage code={groupCode} /> : <App />);
