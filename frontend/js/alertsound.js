// Sound alerts. Browsers only allow audio after a tap or click on the page, so the
// first interaction unlocks it; until then play() returns false and the caller
// retries instead of treating the alert as already sounded.
let ctx = null;
let muted = false;
try { muted = localStorage.getItem("vd.mute") === "1"; } catch { /* private mode */ }

export const isMuted = () => muted;
export function setMuted(v) {
  muted = !!v;
  try { localStorage.setItem("vd.mute", muted ? "1" : "0"); } catch { /* private mode */ }
  // muting must also cut off a sentence that is already being spoken (or queued)
  if (muted) { try { if ("speechSynthesis" in window) speechSynthesis.cancel(); } catch { /* no voice */ } }
}

export function unlock() {
  try {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state !== "running") ctx.resume();     // "suspended", or "interrupted" on iPhone
  } catch { /* no audio support */ }
}
export const isReady = () => !!ctx && ctx.state === "running";

function tone(freq, start, dur, type = "square", vol = 0.35) {
  const t0 = ctx.currentTime + start;
  const o = ctx.createOscillator();
  const g = ctx.createGain();
  o.type = type;
  o.frequency.setValueAtTime(freq, t0);
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(vol, t0 + 0.02);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  o.connect(g).connect(ctx.destination);
  o.start(t0);
  o.stop(t0 + dur + 0.05);
}

const PATTERNS = {
  // gentle two-beep heads-up
  caution() { tone(880, 0, 0.18); tone(880, 0.28, 0.18); },
  // upcoming news: three rising beeps
  news() { tone(660, 0, 0.16); tone(880, 0.22, 0.16); tone(1100, 0.44, 0.22); },
  // trade events
  enter() { tone(660, 0, 0.12, "sine", 0.4); tone(990, 0.14, 0.18, "sine", 0.4); },
  tp() { [523, 659, 784, 1047].forEach((f, i) => tone(f, i * 0.12, 0.2, "sine", 0.45)); },
  sl() { tone(440, 0, 0.22, "triangle", 0.45); tone(311, 0.26, 0.32, "triangle", 0.45); },
  win() { tone(784, 0, 0.14, "sine", 0.4); tone(1047, 0.16, 0.22, "sine", 0.4); },
  loss() { tone(392, 0, 0.16, "triangle", 0.4); tone(294, 0.2, 0.26, "triangle", 0.4); },
  // loud two-tone siren, about 3.5 seconds
  danger() {
    for (let i = 0; i < 7; i++) {
      tone(i % 2 ? 720 : 1000, i * 0.5, 0.46, "sawtooth", 0.5);
    }
  },
};

export function play(kind) {
  if (muted) return true;           // muted counts as handled, so it does not pile up
  if (!isReady()) return false;
  (PATTERNS[kind] || PATTERNS.caution)();
  return true;
}

// Spoken message through the browser's own voice, e.g. "Order placed".
export function speak(text) {
  if (muted || !("speechSynthesis" in window)) return false;
  try {
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 1.0;
    u.volume = 1.0;
    speechSynthesis.cancel();
    speechSynthesis.speak(u);
    return true;
  } catch { return false; }
}

// Re-sounds an alert while it stays active. keys: Map(key -> {kind, every}) in ms.
const last = new Map();
export function sync(active) {
  const now = Date.now();
  for (const k of [...last.keys()]) if (!active.has(k)) last.delete(k);
  for (const [k, a] of active) {
    const at = last.get(k);
    if (at === undefined || (a.every && now - at >= a.every)) {
      if (play(a.kind)) {
        last.set(k, now);
        // the voice follows the beeps; the siren is about 3.5 s long
        if (a.say) setTimeout(() => speak(a.say), a.kind === "danger" ? 3700 : 900);
      }
    }
  }
}
