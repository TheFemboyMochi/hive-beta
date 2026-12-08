/* The Hive core: an animated presence orb, painted in the persona's palette.
 *
 * Layers, back to front:
 *   halo       soft glow behind everything
 *   shell      a 3D globe of drifting sparks (Fibonacci sphere, depth-faded)
 *   ribbons    tilted orbits sweeping through the shell
 *   arcs       flat HUD rings with gaps and ticks, counter-rotating
 *   comb       a band of hexagon cells that light up in waves (the "hive")
 *   core       the bright heart, breathing
 *
 * States change the energy: idle breathes, thinking spins up, listening
 * ripples, speaking flares once, error flickers. No dependencies, one shared
 * animation loop for every orb on the page, and it slows to a crawl when the
 * user prefers reduced motion.
 */

(function () {
  "use strict";

  const TAU = Math.PI * 2;
  const reduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const ENERGY = { idle: 0.45, thinking: 0.9, listening: 0.7, speaking: 1, error: 0.4 };
  const SPIN = { idle: 0.12, thinking: 0.55, listening: 0.25, speaking: 0.35, error: 0.05 };

  function hexToRgb(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return [240, 177, 114];
    const n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function rgba(c, a) {
    return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  }

  function mix(a, b, t) {
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  }

  // Deterministic noise so every orb looks the same on every load.
  function rand(seed) {
    const x = Math.sin(seed * 12.9898 + 78.233) * 43758.5453;
    return x - Math.floor(x);
  }

  const orbs = new Set();
  let last = 0;
  let running = false;

  function loop(now) {
    const dt = Math.min(0.05, last ? (now - last) / 1000 : 0.016);
    last = now;
    for (const orb of orbs) {
      if (!orb.canvas.isConnected) {
        orbs.delete(orb);
        continue;
      }
      // Hidden (presence view closed, tab in the background): skip the paint.
      if (!orb.canvas.getClientRects().length) continue;
      orb.frame(dt * (reduced ? 0.15 : 1));
    }
    if (orbs.size) requestAnimationFrame(loop);
    else running = false;
  }

  function start() {
    if (running) return;
    running = true;
    last = 0;
    requestAnimationFrame(loop);
  }

  class Orb {
    constructor(canvas, options = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.detail = options.detail || "high"; // high | low
      this.size = options.size || 0; // 0: follow the element's box
      this.state = "idle";
      this.energy = ENERGY.idle;
      this.spin = SPIN.idle;
      this.flare = 0;
      this.t = rand(canvas.width || 1) * 100;
      this.angle = 0;
      this.colors = null;
      this.target = null;
      this.setPalette(options.palette || {});
      this.colors = { ...this.target };
      this.build();
      orbs.add(this);
      start();
    }

    build() {
      const count = this.detail === "low" ? 110 : 900;
      this.points = [];
      const golden = Math.PI * (3 - Math.sqrt(5));
      for (let i = 0; i < count; i++) {
        const y = 1 - (i / (count - 1)) * 2;
        const r = Math.sqrt(1 - y * y);
        const theta = golden * i;
        // Jitter the radius so the shell reads as debris, not a wireframe.
        const radius = 0.78 + rand(i + 1) * 0.3;
        this.points.push({
          x: Math.cos(theta) * r * radius,
          y: y * radius,
          z: Math.sin(theta) * r * radius,
          size: 0.4 + rand(i + 7) * 1.3,
          twinkle: rand(i + 13) * TAU,
          streak: rand(i + 21) > 0.4,
        });
      }
      this.ribbons = [];
      const ribbonCount = this.detail === "low" ? 2 : 5;
      for (let i = 0; i < ribbonCount; i++) {
        this.ribbons.push({
          tiltX: rand(i + 31) * Math.PI,
          tiltZ: rand(i + 37) * Math.PI,
          radius: 0.35 + rand(i + 41) * 0.45,
          speed: (0.4 + rand(i + 43) * 0.8) * (i % 2 ? -1 : 1),
          span: 0.35 + rand(i + 47) * 0.5,
        });
      }
      this.arcs = [
        { r: 1.1, width: 1.2, speed: 0.25, gaps: 3, ticks: 0 },
        { r: 1.2, width: 2.2, speed: -0.16, gaps: 5, ticks: 0 },
        { r: 1.3, width: 0.8, speed: 0.08, gaps: 1, ticks: 72 },
      ];
      if (this.detail === "low") this.arcs = [{ r: 1.18, width: 1.4, speed: 0.3, gaps: 3, ticks: 0 }];
      this.cells = this.detail === "low" ? 0 : 30;
    }

    setPalette(palette) {
      this.target = {
        accent: hexToRgb(palette.accent),
        core: hexToRgb(palette.core || palette.accent),
        ring: hexToRgb(palette.ring || palette.accent),
        spark: hexToRgb(palette.spark || "#ffffff"),
      };
    }

    setState(state) {
      if (!(state in ENERGY)) state = "idle";
      this.state = state;
      if (state === "speaking") this.flare = 1;
    }

    pulse() {
      this.flare = 1;
    }

    resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const box = this.size || Math.min(this.canvas.clientWidth, this.canvas.clientHeight) || 120;
      const px = Math.round(box * dpr);
      if (this.canvas.width !== px || this.canvas.height !== px) {
        this.canvas.width = px;
        this.canvas.height = px;
      }
      return { px, dpr };
    }

    frame(dt) {
      // Ease toward the state's energy and the persona's colours.
      const goal = ENERGY[this.state];
      this.energy += (goal - this.energy) * Math.min(1, dt * 3);
      this.spin += (SPIN[this.state] - this.spin) * Math.min(1, dt * 2);
      this.flare = Math.max(0, this.flare - dt * 1.4);
      for (const key of Object.keys(this.target)) {
        this.colors[key] = mix(this.colors[key], this.target[key], Math.min(1, dt * 4));
      }
      this.t += dt;
      this.angle += dt * this.spin * TAU * 0.25;

      const { px } = this.resize();
      const ctx = this.ctx;
      const c = px / 2;
      const R = px * 0.3;
      const e = this.energy + this.flare * 0.6;
      const flicker = this.state === "error" ? 0.6 + 0.4 * Math.abs(Math.sin(this.t * 23)) : 1;
      const col = this.colors;

      ctx.clearRect(0, 0, px, px);
      ctx.globalCompositeOperation = "lighter";

      // Halo.
      const halo = ctx.createRadialGradient(c, c, R * 0.2, c, c, R * 1.65);
      halo.addColorStop(0, rgba(col.ring, 0.32 * e * flicker));
      halo.addColorStop(0.6, rgba(col.ring, 0.1 * e));
      halo.addColorStop(1, rgba(col.ring, 0));
      ctx.fillStyle = halo;
      ctx.fillRect(0, 0, px, px);

      this.drawShell(ctx, c, R, e, flicker);
      this.drawRibbons(ctx, c, R, e);
      this.drawArcs(ctx, c, R, e, px);
      if (this.cells) this.drawComb(ctx, c, R, e);
      this.drawCore(ctx, c, R, e, flicker);

      ctx.globalCompositeOperation = "source-over";
    }

    rotate(p, ay, ax) {
      const cy = Math.cos(ay);
      const sy = Math.sin(ay);
      const x = p.x * cy - p.z * sy;
      const z = p.x * sy + p.z * cy;
      const cx = Math.cos(ax);
      const sx = Math.sin(ax);
      return { x, y: p.y * cx - z * sx, z: p.y * sx + z * cx };
    }

    drawShell(ctx, c, R, e, flicker) {
      const ay = this.angle;
      const ax = 0.42 + Math.sin(this.t * 0.11) * 0.08;
      const listening = this.state === "listening";
      const lowDetail = this.detail === "low";
      for (const p of this.points) {
        const q = this.rotate(p, ay, ax);
        const depth = (q.z + 1.2) / 2.4; // 0 back, 1 front
        let scale = 1;
        if (listening) scale += 0.06 * Math.sin(this.t * 6 - p.y * 4);
        const x = c + q.x * R * scale;
        const y = c + q.y * R * scale;
        const tw = 0.55 + 0.45 * Math.sin(this.t * (1.5 + e * 3) + p.twinkle);
        const alpha = (0.14 + depth * 0.86) * tw * (0.6 + e * 0.7) * flicker;
        const color = mix(this.colors.ring, this.colors.spark, depth * depth);
        if (p.streak && !lowDetail) {
          // A short tangential streak reads as motion, like a long exposure.
          const back = this.rotate(p, ay - 0.09 - e * 0.12, ax);
          ctx.strokeStyle = rgba(color, alpha * 0.8);
          ctx.lineWidth = Math.max(0.7, p.size * R * 0.014);
          ctx.beginPath();
          ctx.moveTo(c + back.x * R * scale, c + back.y * R * scale);
          ctx.lineTo(x, y);
          ctx.stroke();
        } else {
          ctx.fillStyle = rgba(color, alpha);
          const s = Math.max(0.8, p.size * R * (lowDetail ? 0.03 : 0.015) * (0.6 + depth));
          ctx.fillRect(x - s / 2, y - s / 2, s, s);
        }
      }
    }

    drawRibbons(ctx, c, R, e) {
      const steps = this.detail === "low" ? 24 : 64;
      for (const ribbon of this.ribbons) {
        const phase = this.t * ribbon.speed * (0.5 + e);
        let prev = null;
        for (let i = 0; i <= steps; i++) {
          const a = phase + (i / steps) * TAU * ribbon.span;
          const p = {
            x: Math.cos(a) * ribbon.radius,
            y: 0,
            z: Math.sin(a) * ribbon.radius,
          };
          let q = this.rotate(p, ribbon.tiltZ + this.angle * 0.5, ribbon.tiltX);
          const point = { x: c + q.x * R, y: c + q.y * R, depth: (q.z + 1) / 2 };
          if (prev) {
            const fade = Math.sin((i / steps) * Math.PI); // taper both ends
            ctx.strokeStyle = rgba(
              mix(this.colors.ring, this.colors.core, point.depth),
              fade * (0.15 + point.depth * 0.5) * (0.4 + e * 0.8)
            );
            ctx.lineWidth = Math.max(0.6, R * 0.012 * (0.5 + fade));
            ctx.beginPath();
            ctx.moveTo(prev.x, prev.y);
            ctx.lineTo(point.x, point.y);
            ctx.stroke();
          }
          prev = point;
        }
      }
    }

    drawArcs(ctx, c, R, e, px) {
      for (const arc of this.arcs) {
        const radius = R * arc.r;
        const rot = this.t * arc.speed * (0.6 + e * 1.4);
        const alpha = 0.22 + e * 0.35;
        ctx.strokeStyle = rgba(this.colors.ring, alpha);
        ctx.lineWidth = Math.max(0.7, arc.width * px * 0.0028);
        const segment = TAU / arc.gaps;
        for (let g = 0; g < arc.gaps; g++) {
          const start = rot + g * segment + segment * 0.08;
          const end = start + segment * (0.55 + rand(g + arc.r * 10) * 0.3);
          ctx.beginPath();
          ctx.arc(c, c, radius, start, end);
          ctx.stroke();
        }
        if (arc.ticks) {
          ctx.lineWidth = Math.max(0.5, px * 0.0018);
          for (let i = 0; i < arc.ticks; i++) {
            const a = rot * 0.5 + (i / arc.ticks) * TAU;
            const long = i % 6 === 0;
            const inner = radius + R * 0.02;
            const outer = radius + R * (long ? 0.08 : 0.04);
            ctx.strokeStyle = rgba(this.colors.ring, (long ? 0.5 : 0.22) * (0.5 + e * 0.6));
            ctx.beginPath();
            ctx.moveTo(c + Math.cos(a) * inner, c + Math.sin(a) * inner);
            ctx.lineTo(c + Math.cos(a) * outer, c + Math.sin(a) * outer);
            ctx.stroke();
          }
        }
      }
    }

    drawComb(ctx, c, R, e) {
      const radius = R * 1.47;
      const size = R * 0.055;
      const speed = this.state === "thinking" ? 2.6 : 0.8;
      for (let i = 0; i < this.cells; i++) {
        const a = (i / this.cells) * TAU - this.t * 0.05;
        const wave = 0.5 + 0.5 * Math.sin(this.t * speed - i * 0.55);
        const lit = Math.pow(wave, 3) * (0.35 + e);
        const x = c + Math.cos(a) * radius;
        const y = c + Math.sin(a) * radius;
        ctx.beginPath();
        for (let k = 0; k < 6; k++) {
          const ha = a + (k / 6) * TAU;
          const hx = x + Math.cos(ha) * size;
          const hy = y + Math.sin(ha) * size;
          if (k === 0) ctx.moveTo(hx, hy);
          else ctx.lineTo(hx, hy);
        }
        ctx.closePath();
        ctx.strokeStyle = rgba(this.colors.ring, 0.12 + lit * 0.5);
        ctx.lineWidth = Math.max(0.6, R * 0.008);
        ctx.stroke();
        if (lit > 0.25) {
          ctx.fillStyle = rgba(this.colors.core, lit * 0.25);
          ctx.fill();
        }
      }
    }

    drawCore(ctx, c, R, e, flicker) {
      const breath = 1 + Math.sin(this.t * (1.2 + e * 2)) * 0.07;
      const radius = R * (0.26 + e * 0.08 + this.flare * 0.12) * breath;
      const core = ctx.createRadialGradient(c, c, 0, c, c, radius * 2.2);
      core.addColorStop(0, rgba(this.colors.spark, 0.95 * flicker));
      core.addColorStop(0.18, rgba(this.colors.core, 0.75 * flicker));
      core.addColorStop(0.5, rgba(this.colors.ring, 0.22 * (0.5 + e)));
      core.addColorStop(1, rgba(this.colors.ring, 0));
      ctx.fillStyle = core;
      ctx.beginPath();
      ctx.arc(c, c, radius * 2.2, 0, TAU);
      ctx.fill();
      // A small swirl inside the heart.
      ctx.strokeStyle = rgba(this.colors.spark, 0.35 + e * 0.3);
      ctx.lineWidth = Math.max(0.6, R * 0.01);
      for (let i = 0; i < 3; i++) {
        const start = this.t * (1 + i * 0.6) * (i % 2 ? -1 : 1) + i;
        ctx.beginPath();
        ctx.ellipse(c, c, radius * (0.9 + i * 0.25), radius * (0.45 + i * 0.12), start * 0.3, start, start + 2.2);
        ctx.stroke();
      }
    }
  }

  window.HiveOrb = Orb;
})();
