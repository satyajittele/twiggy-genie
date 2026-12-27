// The page a friend sees after opening a shared group-order link. No account needed.
import { useEffect, useState } from 'react';
import { api, rupees } from './api.ts';
import { VegMark } from './Shop.tsx';

interface Group {
  host: string; restaurant: string;
  dishes: { dish_id: string; name: string; price: number; veg_type: string; allergens: string[] }[];
  items: { name: string; quantity: number; added_by: string }[];
}

export function GroupPage({ code }: { code: string }) {
  const [group, setGroup] = useState<Group>();
  const [name, setName] = useState('');
  const [message, setMessage] = useState('');

  useEffect(() => { api<Group>(`/group/${code}`).then(setGroup).catch((e) => setMessage(e.message)); }, [code]);

  if (!group) return <p className="page-message">{message || 'Loading the group order…'}</p>;

  const add = (dish: Group['dishes'][number]) => {
    if (!name.trim()) { setMessage('Enter your name first, so the host knows who it is for.'); return; }
    api<Group>(`/group/${code}/items`, 'POST', { name: name.trim(), dish_id: dish.dish_id, quantity: 1 })
      .then((next) => { setGroup(next); setMessage(`${dish.name} added. ${group.host} will place the order.`); })
      .catch((e) => setMessage(e.message));
  };

  return (
    <main className="group">
      <p className="wordmark">Twiggy</p>
      <h1>{group.host} is ordering from {group.restaurant}</h1>
      <p className="muted">Pick your dishes. {group.host} pays and places the order. Dishes that do not fit {group.host}'s diet or allergies are hidden.</p>
      <label>Your name<input maxLength={30} value={name} onChange={(e) => setName(e.target.value)} /></label>
      {message && <p className="notice" role="status">{message}</p>}
      <section>
        <h2>In the order so far</h2>
        <ul>{group.items.map((item, i) => <li key={i}>{item.quantity} × {item.name} <span className="muted">for {item.added_by || group.host}</span></li>)}</ul>
      </section>
      <section>
        <h2>Menu</h2>
        <ul className="menu">
          {group.dishes.map((dish) => (
            <li key={dish.dish_id}>
              <VegMark type={dish.veg_type} />
              <div><strong>{dish.name}</strong>
                <span className="muted">{rupees(dish.price)}{dish.allergens.length > 0 && ` · contains ${dish.allergens.map((a) => a.replace(/_/g, ' ')).join(', ')}`}</span></div>
              <button className="secondary" onClick={() => add(dish)}>Add</button>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}
