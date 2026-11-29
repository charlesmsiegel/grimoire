// The mounted chat admits one microphone interaction at a time. A controller retains
// its claim until that interaction's asynchronous capture and cleanup finish.
export function spokenTurn() {
  let capture = null;
  const listeners = new Set();
  const notify = () => { for (const listener of listeners) listener(capture?.kind ?? null); };

  return {
    get owner() { return capture?.kind ?? null; },
    subscribe(listener) { listeners.add(listener); },
    claim(kind) {
      if (capture) return null;
      const opened = { kind };
      capture = opened;
      notify();
      return () => {
        if (capture !== opened) return;
        capture = null;
        notify();
      };
    },
  };
}
