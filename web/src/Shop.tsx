// The signed-in screen: header, chat, and the live cart with orders.
import { useCallback, useEffect, useRef, useState } from 'react';
import { ProfileFields, type ProfileForm } from './Account.tsx';
import { api, dietLabel, label, rupees, type Cart, type Meta, type Order, type User } from './api.ts';
import { Chat, type ChatHandle } from './Chat.tsx';

const STAGES = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED'];
const NEWS: Record<string, string> = {
  ACCEPTED: 'The restaurant accepted your order.',
  PREPARING: 'Your food is being prepared.',
  OUT_FOR_DELIVERY: 'Your order is out for delivery.',
  DELIVERED: 'Your order was delivered. Enjoy your meal!',
  CANCELLED: 'Your order was cancelled.',
};

export function Shop({ user, meta, onUser }: { user: User; meta: Meta; onUser: (user: User | null) => void }) {
  const [cart, setCart] = useState<Cart>();
  const [orders, setOrders] = useState<Order[]>([]);
  const [dialog, setDialog] = useState<'profile' | 'connect'>();
  const [notice, setNotice] = useState('');
  const chat = useRef<ChatHandle>(null);

  const loadOrders = useCallback(() => api('/orders').then((r) => setOrders(r.orders)).catch(() => {}), []);
  const loadCart = useCallback(() => api<Cart>('/cart').then(setCart).catch(() => {}), []);

  useEffect(() => {
    void loadCart();
    void loadOrders();
    const events = new EventSource('/api/events');
    events.addEventListener('order_status', (event) => {
      const { order_id, status } = JSON.parse(event.data);
      setOrders((all) => all.map((o) => (o.order_id === order_id
        ? { ...o, status, can_cancel: status === 'ACCEPTED' } : o)));
      if (NEWS[status]) chat.current?.notify(NEWS[status]);
    });
    events.addEventListener('cart', (event) => {
      const next: Cart = JSON.parse(event.data);
      setCart(next);
      const friend = next.items.findLast((item) => item.added_by)?.added_by;
      chat.current?.notify(`${friend ?? 'A friend'} added something to your group order.`);
    });
    return () => events.close();
  }, [loadCart, loadOrders]);

  const run = (work: Promise<unknown>) => work.catch((e) => setNotice(e.message));
  const setQuantity = (dishId: string, quantity: number) =>
    run(api<Cart>(`/cart/items/${dishId}`, 'PATCH', { quantity }).then(setCart));
  const share = () => run(api('/group', 'POST', {}).then(async ({ path }) => {
    const url = location.origin + path;
    await navigator.clipboard.writeText(url).catch(() => {});
    setNotice(`Group link copied: ${url}`);
  }));
  const logout = () => run(api('/auth/logout', 'POST', {}).then(() => onUser(null)));

  return (
    <div className="shop">
      <header>
        <p className="wordmark">Twiggy</p>
        <button className="profile-summary" onClick={() => setDialog('profile')} title="Edit profile">
          {dietLabel[user.diet]}{user.allergens.length > 0 && `, no ${user.allergens.map((a) => a.replace(/_/g, ' ')).join(', ')}`}
          <span> · {user.city} · {rupees(user.budget)}</span>
        </button>
        <nav>
          <button onClick={() => setDialog('connect')}>Connect an assistant</button>
          <button onClick={logout}>Log out</button>
        </nav>
      </header>

      <Chat ref={chat} user={user} onCart={setCart} onOrder={() => void loadOrders()} />

      <aside aria-label="Cart and orders">
        <section className="cart">
          <h2>Your cart</h2>
          {!cart?.items.length ? <p className="muted">Empty for now. Tell Genie what you feel like.</p> : (
            <>
              <p className="muted">{cart.restaurant!.name} · about {cart.eta_minutes} min</p>
              <ul>
                {cart.items.map((item) => (
                  <li key={item.dish_id + item.added_by}>
                    <VegMark type={item.veg_type} />
                    <div>
                      <strong>{item.name}</strong>
                      <span className="muted">
                        {rupees(item.unit_price)}{item.allergens.length > 0 && ` · contains ${item.allergens.map((a) => a.replace(/_/g, ' ')).join(', ')}`}
                        {item.added_by && ` · added by ${item.added_by}`}
                      </span>
                    </div>
                    {item.added_by ? <span className="quantity">{item.quantity}</span> : (
                      <div className="stepper">
                        <button aria-label={`One less ${item.name}`} onClick={() => setQuantity(item.dish_id, item.quantity - 1)}>−</button>
                        <span>{item.quantity}</span>
                        <button aria-label={`One more ${item.name}`} onClick={() => setQuantity(item.dish_id, item.quantity + 1)}>+</button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
              <p className="total"><span>Total</span><strong>{rupees(cart.total)}</strong></p>
              {cart.warnings.map((warning) => <p key={warning} className="warning">{warning}</p>)}
              <button className="primary" onClick={() => chat.current?.send('checkout')}>Review and order</button>
              <button className="secondary" onClick={share}>Order with friends</button>
            </>
          )}
          {notice && <p className="notice" role="status">{notice} <button className="link" onClick={() => setNotice('')}>Dismiss</button></p>}
        </section>

        {orders.length > 0 && (
          <section>
            <h2>Orders</h2>
            {orders.slice(0, 4).map((order) => (
              <article key={order.order_id} className="order">
                <p><strong>{order.restaurant.name}</strong><span>{rupees(order.total)}</span></p>
                <p className="muted">{order.items.map((i) => `${i.quantity} × ${i.name}`).join(', ')}</p>
                {STAGES.includes(order.status) && (
                  <div className="progress" role="img" aria-label={label(order.status)}>
                    {STAGES.map((stage, i) => <i key={stage} className={i <= STAGES.indexOf(order.status) ? 'reached' : ''} />)}
                  </div>
                )}
                <p className="status"><span>{label(order.status)}</span>
                  {order.can_cancel && <button className="link" onClick={() =>
                    run(api(`/orders/${order.order_id}/cancel`, 'POST', {}).finally(loadOrders))}>Cancel order</button>}
                </p>
              </article>
            ))}
          </section>
        )}
      </aside>

      {dialog === 'profile' && <ProfileDialog user={user} meta={meta} onClose={() => setDialog(undefined)}
        onSaved={(saved) => { onUser(saved); setDialog(undefined); void loadCart(); }} />}
      {dialog === 'connect' && <ConnectDialog onClose={() => setDialog(undefined)} />}
    </div>
  );
}

/** The green, brown and yellow square marks that Indian food labels use. */
export const VegMark = ({ type }: { type: string }) => (
  <span className={`veg-mark ${type}`} role="img" aria-label={{ veg: 'Vegetarian', egg: 'Contains egg', nonveg: 'Non-vegetarian' }[type]} />
);

function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return (
    <dialog ref={ref} onClose={onClose} aria-label={title}>
      <h2>{title}</h2>
      {children}
      <button type="button" className="link" onClick={onClose}>Close</button>
    </dialog>
  );
}

function ProfileDialog({ user, meta, onClose, onSaved }: { user: User; meta: Meta; onClose: () => void; onSaved: (user: User) => void }) {
  // Stored as "street, area, city".
  const parts = user.address.split(', ');
  const [form, setForm] = useState<ProfileForm>({ ...user, area: parts.at(-2)!, address: parts.slice(0, -2).join(', ') });
  const [error, setError] = useState('');
  return (
    <Dialog title="Your profile" onClose={onClose}>
      <form onSubmit={(event) => {
        event.preventDefault();
        const { name, city, area, address, diet, allergens, budget } = form;
        api('/profile', 'PUT', { name, city, area, address, diet, allergens, budget })
          .then((r) => onSaved(r.user)).catch((e) => setError(e.message));
      }}>
        <ProfileFields form={form} meta={meta} onChange={setForm} />
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary">Save profile</button>
      </form>
    </Dialog>
  );
}

function ConnectDialog({ onClose }: { onClose: () => void }) {
  const [token, setToken] = useState('');
  const [active, setActive] = useState(0);
  const [cancelled, setCancelled] = useState(false);
  const [error, setError] = useState('');
  const fail = (e: Error) => setError(e.message);
  useEffect(() => { api('/mcp-token').then((r) => setActive(r.active)).catch(fail); }, []);
  const create = () => api('/mcp-token', 'POST', {})
    .then((r) => { setToken(r.token); setActive((n) => n + 1); setCancelled(false); }).catch(fail);
  const cancel = () => api('/mcp-token', 'DELETE')
    .then(() => { setToken(''); setActive(0); setCancelled(true); }).catch(fail);
  const url = `${location.origin}/mcp`;
  const setup = JSON.stringify({ mcpServers: { twiggy: { url, headers: { Authorization: `Bearer ${token}` } } } }, null, 2);
  return (
    <Dialog title="Connect an assistant" onClose={onClose}>
      <p>Order from Cursor, Claude or any other assistant that supports MCP. Your diet and allergy rules apply there too.</p>
      <label>MCP address<input readOnly value={url} onFocus={(e) => e.target.select()} /></label>
      {token ? (
        <>
          <label>Setup for Cursor (mcp.json)<textarea readOnly rows={10} value={setup} onFocus={(e) => e.target.select()} /></label>
          <p className="warning">This token can order in your name. It is shown only once and works for 1 day.</p>
        </>
      ) : (
        <button className="primary" onClick={create}>Create access token</button>
      )}
      {active > 0 && (
        <button className="secondary" onClick={cancel}>
          {active === 1 ? 'Cancel my active token' : `Cancel my ${active} active tokens`}
        </button>
      )}
      {cancelled && <p role="status">Cancelled. Connected assistants can no longer use your account.</p>}
      {error && <p className="error" role="alert">{error}</p>}
    </Dialog>
  );
}
