// Types and calls shared by all screens.
export interface User {
  name: string; email: string | null; city: string; address: string;
  diet: string; allergens: string[]; budget: number;
}
export interface Meta { areas: Record<string, { name: string }[]>; diets: string[]; allergens: string[]; llm: string | null }
export interface CartItem {
  dish_id: string; name: string; quantity: number; unit_price: number; line_total: number;
  veg_type: string; spice_level: number; allergens: string[]; added_by: string;
}
export interface Cart {
  restaurant: { restaurant_id: string; name: string } | null;
  items: CartItem[]; total: number; budget: number; over_budget: boolean;
  eta_minutes: number | null; warnings: string[];
}
export interface Order {
  order_id: string; status: string; restaurant: { name: string };
  items: { name: string; quantity: number }[]; total: number; eta_minutes: number;
  address: string; placed_at: string; can_cancel: boolean;
}
export interface Suggestions {
  meal: string; usual: { restaurant: string; dish: string } | null;
  dishes: { name: string; price: number; restaurant: string; eta_minutes: number }[];
}

export const rupees = (amount: number) => `₹${amount.toLocaleString('en-IN')}`;
export const label = (text: string) => {
  const words = text.replace(/_/g, ' ').toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
};
export const dietLabel: Record<string, string> = {
  veg: 'Vegetarian', nonveg: 'Non-vegetarian', jain: 'Jain', eggetarian: 'Eggetarian',
};

export async function api<T = any>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error?.message ?? 'Something went wrong. Please try again.');
  return data;
}

/** Sends a chat message and calls onEvent for every server-sent event as it arrives. */
export async function streamChat(
  message: string, conversationId: string | undefined, onEvent: (event: string, data: any) => void,
) {
  const response = await fetch('/api/chat', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, conversation_id: conversationId }),
  });
  if (!response.ok || !response.body) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error?.message ?? 'Genie is not reachable right now.');
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const blocks = buffer.split('\n\n');
    buffer = blocks.pop()!;
    for (const block of blocks) {
      const [event, data] = block.split('\n');
      if (event?.startsWith('event: ') && data) onEvent(event.slice(7), JSON.parse(data.slice(6)));
    }
  }
}
