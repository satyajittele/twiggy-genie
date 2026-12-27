// Voice ordering with the browser's own speech engines. No audio passes through our server.
const Recognition = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition;
export const canListen = Boolean(Recognition);
export const canSpeak = 'speechSynthesis' in window;

/** Listens for one sentence. en-IN also copes well with Hinglish. Returns a stop function. */
export function listen(onText: (text: string, final: boolean) => void, onEnd: (error?: string) => void) {
  const recognition = new Recognition();
  recognition.lang = 'en-IN';
  recognition.interimResults = true;
  let error: string | undefined;
  recognition.onresult = (event: any) => {
    const result = event.results[event.results.length - 1];
    onText(result[0].transcript, result.isFinal);
  };
  recognition.onerror = (event: any) => {
    if (event.error === 'not-allowed') error = 'Allow the microphone in your browser to order by voice.';
    else if (event.error === 'no-speech') error = 'I did not hear anything. Please try again.';
    else if (event.error !== 'aborted') error = 'Voice input is not available right now.';
  };
  recognition.onend = () => onEnd(error);
  recognition.start();
  return () => recognition.stop();
}

export function speak(text: string) {
  if (!canSpeak) return;
  speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text.replace(/\*\*/g, '').replace(/₹\s?([\d,]+)/g, '$1 rupees').replace(/×/g, ''));
  utterance.lang = 'en-IN';
  speechSynthesis.speak(utterance);
}
export const stopSpeaking = () => { if (canSpeak) speechSynthesis.cancel(); };
