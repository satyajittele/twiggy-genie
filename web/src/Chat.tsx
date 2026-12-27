// The conversation with Genie: streamed text, a readable tool trace, and voice in and out.
import { useEffect, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from 'react';
import { api, streamChat, type Cart, type Suggestions, type User } from './api.ts';
import { canListen, canSpeak, listen, speak, stopSpeaking } from './speech.ts';

interface ToolStep { id: string; name: string; args: object; summary?: string; ok?: boolean; ms?: number }
interface Message { from: 'user' | 'genie' | 'news'; text: string; steps: ToolStep[]; confirm?: 'first' | 'second' | 'explicit'; busy?: boolean }
export interface ChatHandle { send: (text: string) => void; notify: (text: string) => void }

const TOOL_LABELS: Record<string, string> = {
  search_restaurants: 'Searched restaurants', get_menu: 'Read the menu', add_to_cart: 'Added to cart',
  update_cart_item: 'Changed the cart', view_cart: 'Checked the cart', preview_order: 'Prepared the preview',
  place_order: 'Placed the order', track_order: 'Checked the order', cancel_order: 'Cancelled the order',
  get_usual_order: 'Looked up your usual',
};

export function Chat({ ref, user, onCart, onOrder }: {
  ref: Ref<ChatHandle>; user: User; onCart: (cart: Cart) => void; onOrder: () => void;
}) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const [voiceReplies, setVoiceReplies] = useState(false);
  const [hint, setHint] = useState('');
  const [suggestions, setSuggestions] = useState<Suggestions>();
  const conversation = useRef<string | undefined>(undefined);
  const stopListening = useRef<() => void>(undefined);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => { api<Suggestions>('/suggestions').then(setSuggestions).catch(() => {}); }, [user]);
  useEffect(() => { end.current?.scrollIntoView({ block: 'end' }); }, [messages]);

  /** Changes the message that is being streamed, which is always the last one from Genie. */
  const patch = (change: (message: Message) => Message) => setMessages((all) => {
    const index = all.findLastIndex((m) => m.from === 'genie');
    return all.map((m, i) => (i === index ? change(m) : m));
  });

  async function send(text: string, spoken = voiceReplies) {
    const message = text.trim();
    if (!message || busy) return;
    stopSpeaking();
    setDraft('');
    setHint('');
    setBusy(true);
    setMessages((all) => [...all.map((m) => ({ ...m, confirm: undefined })),
      { from: 'user', text: message, steps: [] }, { from: 'genie', text: '', steps: [], busy: true }]);
    try {
      await streamChat(message, conversation.current, (event, data) => {
        if (event === 'start') conversation.current = data.conversation_id;
        if (event === 'delta') patch((m) => ({ ...m, text: m.text + data.text }));
        if (event === 'tool_call') patch((m) => ({ ...m, steps: [...m.steps, data] }));
        if (event === 'tool_result') patch((m) => ({ ...m, steps: m.steps.map((s) => (s.id === data.id ? { ...s, ...data } : s)) }));
        if (event === 'cart') onCart(data);
        if (event === 'preview') patch((m) => ({ ...m, confirm: 'first' }));
        if (event === 'second_confirmation') patch((m) => ({ ...m, confirm: 'second' }));
        if (event === 'order') onOrder();
        if (event === 'error') patch((m) => ({ ...m, text: data.message }));
        if (event === 'done') {
          if (!data.awaiting_confirmation) patch((m) => ({ ...m, confirm: undefined }));
          if (spoken) speak(data.reply);
        }
      });
    } catch (error) {
      patch((m) => ({ ...m, text: (error as Error).message }));
    } finally {
      patch((m) => ({ ...m, busy: false }));
      setBusy(false);
    }
  }

  useImperativeHandle(ref, () => ({
    send: (text) => void send(text),
    notify: (text) => setMessages((all) => [...all, { from: 'news', text, steps: [] }]),
  }));

  function toggleMicrophone() {
    if (listening) { stopListening.current?.(); return; }
    stopSpeaking();
    setHint('');
    setListening(true);
    setVoiceReplies(true); // someone who talks to Genie wants to hear the answer
    stopListening.current = listen(
      (text, final) => { setDraft(text); if (final) void send(text, true); },
      (error) => { setListening(false); if (error) setHint(error); },
    );
  }

  const starters = [
    ...(suggestions?.usual ? [`My usual from ${suggestions.usual.restaurant}`] : []),
    ...(suggestions?.dishes.map((d) => `${d.name.replace(/ \(.*\)$/, '')} from ${d.restaurant}`) ?? []),
    'Something spicy under 300',
  ];

  return (
    <main className="chat">
      <div className="messages" aria-live="polite">
        {messages.length === 0 && (
          <div className="welcome">
            <h1>What would you like to eat, {user.name.split(' ')[0]}?</h1>
            {suggestions && <p className="muted">{suggestions.meal} ideas that fit your profile</p>}
            <div className="starters">
              {[...new Set(starters)].map((text) => <button key={text} onClick={() => void send(text)}>{text}</button>)}
            </div>
          </div>
        )}
        {messages.map((message, i) => (
          <div key={i} className={`message ${message.from}`}>
            {message.steps.length > 0 && <Trace steps={message.steps} busy={message.busy} />}
            {message.text && <div className="bubble">{format(message.text)}</div>}
            {message.busy && !message.text && <p className="thinking">Genie is looking…</p>}
            {message.confirm && !message.busy && (
              <div className="confirm">
                <button className="primary" onClick={() => void send('place order')}>
                  {message.confirm === 'second' ? 'Yes, really order' : 'Yes, order it'}
                </button>
                <button className="secondary" onClick={() => void send('no')}>Not yet</button>
              </div>
            )}
          </div>
        ))}
        <div ref={end} />
      </div>

      <form className="composer" onSubmit={(event) => { event.preventDefault(); void send(draft); }}>
        {hint && <p className="hint" role="status">{hint}</p>}
        <input aria-label="Message to Genie" placeholder={listening ? 'Listening…' : 'Tell Genie what you want, in English or Hinglish'}
          maxLength={1000} value={draft} onChange={(e) => setDraft(e.target.value)} />
        {canListen && (
          <button type="button" className={listening ? 'mic active' : 'mic'} aria-pressed={listening} onClick={toggleMicrophone}>
            {listening ? 'Stop' : 'Speak'}
          </button>
        )}
        <button className="primary" disabled={busy || !draft.trim()}>Send</button>
        {canSpeak && (
          <label className="voice-toggle">
            <input type="checkbox" checked={voiceReplies} onChange={(e) => { setVoiceReplies(e.target.checked); if (!e.target.checked) stopSpeaking(); }} />
            Read replies aloud
          </label>
        )}
      </form>
    </main>
  );
}

function Trace({ steps, busy }: { steps: ToolStep[]; busy?: boolean }) {
  return (
    <details className="trace" open={busy}>
      <summary>{steps.length} {steps.length === 1 ? 'step' : 'steps'}: {TOOL_LABELS[steps.at(-1)!.name] ?? steps.at(-1)!.name}</summary>
      <ol>
        {steps.map((step) => (
          <li key={step.id} className={step.ok === false ? 'refused' : ''}>
            <strong>{TOOL_LABELS[step.name] ?? step.name}</strong>
            <code>{step.name}({Object.entries(step.args).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(', ')})</code>
            <span>{step.summary ?? 'Running…'}{step.ms !== undefined && ` (${step.ms} ms)`}</span>
          </li>
        ))}
      </ol>
    </details>
  );
}

/** Turns **bold** and line breaks into elements. React escapes everything else. */
function format(text: string): ReactNode {
  return text.split('\n').filter((line) => line.trim()).map((line, i) => (
    <p key={i}>{line.split(/\*\*(.+?)\*\*/).map((part, j) => (j % 2 ? <strong key={j}>{part}</strong> : part))}</p>
  ));
}
