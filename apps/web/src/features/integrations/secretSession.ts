export type RevealedSecret = { kind: 'key' | 'webhook'; value: string };
export type IntegrationContext = {
  capabilities: string[];
  reveal: (secret: RevealedSecret) => void;
};

/** A request may finish after its form unmounts. Only its originating session can show the result. */
export function createSecretSession(show: (secret: RevealedSecret | null) => void) {
  let current: RevealedSecret | null = null;
  let generation = 0;
  return {
    capture() {
      const issued = generation;
      return (secret: RevealedSecret) => {
        if (issued !== generation || current || !secret.value) return;
        current = secret;
        show(secret);
      };
    },
    clear() {
      generation += 1;
      current = null;
      show(null);
    },
    invalidate() {
      generation += 1;
      current = null;
    },
  };
}
