// Rotating "thinking…" phrase hook for the Research IDE agent status rows.
import { useEffect, useState } from "react";
import { WAIT_PHRASES } from "@/lib/research-ide-constants";

export function useWordRotator(active: boolean, agent: string) {
  const phrases = [...(WAIT_PHRASES[agent] ?? []), "Working…", "Thinking…"];
  const [idx, setIdx] = useState(0);
  const [fade, setFade] = useState(false);
  useEffect(() => {
    if (!active) { setIdx(0); return; }
    const t = setInterval(() => {
      setFade(true);
      setTimeout(() => { setIdx(i => (i + 1) % phrases.length); setFade(false); }, 300);
    }, 3200);
    return () => clearInterval(t);
  }, [active, agent, phrases.length]);
  return { phrase: phrases[idx], fade };
}
