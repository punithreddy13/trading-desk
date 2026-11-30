// Animated background: slow glowing ribbons (gold -> teal) drifting behind the desk, in the
// spirit of the TradeFuse landing page (our own drawing, not their image).
//
// Cheap on purpose: one fixed canvas, ~30 fps (20 on phones), device-pixel ratio capped, nothing
// drawn while the tab is hidden, and a still frame when the OS asks for reduced motion.
// The "✨ Background" switch in the sidebar turns it off per browser (remembered).
const KEY = "vd.bgfx";

// [y as share of height, wave amplitude, wavelengths across, drift speed, phase, lines, spread px,
//  colour at the right, colour at the left, brightness]
const RIBBONS = [
  { y: 0.66, amp: 0.15, len: 1.05, speed: 0.050, phase: 0.0, lines: 18, spread: 34, c1: [251, 205, 90], c2: [43, 208, 224], a: 0.42 },
  { y: 0.30, amp: 0.10, len: 0.80, speed: -0.035, phase: 2.2, lines: 12, spread: 22, c1: [43, 208, 224], c2: [79, 140, 255], a: 0.26 },
  { y: 0.88, amp: 0.08, len: 0.65, speed: 0.028, phase: 4.1, lines: 9, spread: 16, c1: [245, 185, 66], c2: [45, 212, 131], a: 0.18 },
];

let cv, ctx, w = 0, h = 0, raf = 0, last = 0, on = true;
const t0 = performance.now();
const phone = () => innerWidth < 860;
const reduce = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function size() {
  const dpr = Math.min(window.devicePixelRatio || 1, phone() ? 1.25 : 1.5);
  w = innerWidth; h = innerHeight;
  cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw((performance.now() - t0) / 1000);
}

function ribbon(r, t) {
  const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
  const g = ctx.createLinearGradient(0, 0, w, 0);
  g.addColorStop(0, rgba(r.c2, 0));
  g.addColorStop(0.22, rgba(r.c2, r.a));
  g.addColorStop(0.62, rgba(r.c1, r.a));
  g.addColorStop(1, rgba(r.c1, 0.04));
  ctx.strokeStyle = g;
  const step = Math.max(10, w / 110);
  const n = phone() ? Math.ceil(r.lines * 0.6) : r.lines;
  const yAt = (x, k, i) => {
    const u = x / w;
    const swell = 0.65 + 0.35 * Math.sin(t * 0.09 + r.phase);                     // the wave breathes
    return h * r.y
      + h * r.amp * swell * Math.sin(u * Math.PI * 2 * r.len + t * r.speed * 5 + r.phase)
      + h * r.amp * 0.35 * Math.sin(u * Math.PI * 3.1 - t * r.speed * 3 + r.phase * 1.7)
      + k * r.spread * (1 + 0.7 * Math.sin(u * Math.PI * 2.2 + t * 0.21 + i * 0.12));   // strands fan out
  };
  // soft glow under the bundle: one wide faint stroke
  ctx.globalAlpha = 0.07;
  ctx.lineWidth = r.spread * 0.9;
  ctx.beginPath();
  for (let x = -step; x <= w + step; x += step) (x === -step ? ctx.moveTo : ctx.lineTo).call(ctx, x, yAt(x, 0, 0));
  ctx.stroke();
  // the thin strands, brightest in the middle
  ctx.lineWidth = 1;
  for (let i = 0; i < n; i++) {
    const k = n === 1 ? 0 : i / (n - 1) - 0.5;
    ctx.globalAlpha = Math.max(0.08, 1 - Math.abs(k) * 1.6);
    ctx.beginPath();
    for (let x = -step; x <= w + step; x += step) (x === -step ? ctx.moveTo : ctx.lineTo).call(ctx, x, yAt(x, k, i));
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

function draw(t) {
  ctx.clearRect(0, 0, w, h);
  ctx.globalCompositeOperation = "lighter";
  for (const r of RIBBONS) ribbon(r, t);
  ctx.globalCompositeOperation = "source-over";
}

function frame(now) {
  raf = requestAnimationFrame(frame);
  if (now - last < (phone() ? 50 : 33)) return;     // ~30 fps desktop, ~20 fps phone
  last = now;
  draw((now - t0) / 1000);
}

function apply() {
  cancelAnimationFrame(raf);
  raf = 0;
  cv.style.display = on ? "" : "none";
  document.body.classList.toggle("bgfx-on", on);
  const b = document.getElementById("bgfx-btn");
  if (b) {
    b.textContent = on ? "✨ Background" : "✨ Background off";
    b.classList.toggle("off", !on);
    b.setAttribute("aria-pressed", String(on));
  }
  if (!on) return;
  if (reduce()) draw(20);                            // one still frame, no motion
  else raf = requestAnimationFrame(frame);
}

export function initBackground() {
  try { on = localStorage.getItem(KEY) !== "off"; } catch { /* private window: default on */ }
  cv = document.createElement("canvas");
  cv.id = "bgfx";
  cv.setAttribute("aria-hidden", "true");
  document.body.prepend(cv);
  ctx = cv.getContext("2d");
  size();
  addEventListener("resize", () => { if (on) size(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { cancelAnimationFrame(raf); raf = 0; } else if (on) apply();
  });
  const b = document.getElementById("bgfx-btn");
  if (b) b.onclick = () => {
    on = !on;
    try { localStorage.setItem(KEY, on ? "on" : "off"); } catch { /* not remembered */ }
    if (on) size();
    apply();
  };
  apply();
}
