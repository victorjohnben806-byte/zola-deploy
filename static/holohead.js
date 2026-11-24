/* Zola's holographic face for live voice: a glowing wireframe head drawn on the HUD canvas.
   It's generated in code (no model files), blinks, looks around, and moves its lips with
   Zola's voice using the HUD's audio levels. */
(() => {
    "use strict";
    const ROWS = 46, COLS = 34;
    const MOUTH_Y = -0.415;

    const gauss = (d, w) => Math.exp(-(d * d) / (w * w));
    const g2 = (dx, dy, wx, wy) => Math.exp(-(dx * dx) / (wx * wx) - (dy * dy) / (wy * wy));
    const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
    const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };

    // half-width of the head seen from the front, at height y (top of head = 1.08, chin = -0.95)
    function halfWidth(y) {
        if (y > 0.1) return 0.785 * Math.max(0, 1 - ((y - 0.1) / 1.07) ** 2.2) ** 0.5;              // rounded crown
        if (y > -0.48) return 0.785 - 0.095 * smooth(0.1, -0.48, y); // cheeks
        const k = clamp(-(y + 0.48) / 0.42, 0, 1);                                                 // jaw to a rounded chin
        return 0.69 * Math.sqrt(Math.max(0, 1 - k ** 2.4)) * (1 - 0.18 * k);
    }

    // how far the face surface comes forward at (x, y)
    function depth(x, y) {
        const w = halfWidth(y) || 0.001;
        const u = clamp(x / w, -1, 1);
        let front = 0.8 - 0.14 * smooth(-0.5, -0.9, y);
        if (y > 0) front *= Math.max(0, 1 - (y / 1.18) ** 2) ** 0.5;                   // the crown curves back
        if (y < -0.6) front *= 0.6 + 0.4 * Math.sqrt(Math.max(0, 1 - ((y + 0.6) / 0.32) ** 2)); // so does the chin
        let z = front * Math.sqrt(Math.max(0, 1 - u * u)) ** 0.8;
        const ax = Math.abs(x);
        z += 0.09 * g2(0, y - 0.34, 0.5, 0.06);                           // brow
        z -= 0.16 * g2(ax - 0.29, y - 0.17, 0.14, 0.085);                 // eye sockets
        z += 0.07 * g2(ax - 0.43, y + 0.04, 0.14, 0.12);                  // cheekbones
        const noseH = y < 0.24 && y > -0.24 ? smooth(0.24, -0.08, y) * (1 - smooth(-0.11, -0.24, y)) : 0;
        z += 0.46 * noseH * gauss(x, 0.045 + 0.075 * smooth(0.2, -0.18, y)); // nose
        z += 0.07 * g2(ax - 0.085, y + 0.17, 0.055, 0.045);               // nostril wings
        z -= 0.03 * g2(ax - 0.2, y + 0.22, 0.05, 0.14);                   // smile lines
        z += 0.07 * g2(x, y - (MOUTH_Y + 0.045), 0.17, 0.035);            // upper lip
        z += 0.085 * g2(x, y - (MOUTH_Y - 0.055), 0.15, 0.045);           // lower lip
        z -= 0.035 * g2(x, y - MOUTH_Y, 0.19, 0.012);                      // mouth line
        z += 0.07 * g2(x, y + 0.74, 0.17, 0.09);                           // chin
        return z;
    }

    // base mesh, built once
    const mesh = [];
    for (let i = 0; i < ROWS; i++) {
        const y = 1.15 - (i / (ROWS - 1)) * 2.03;
        const row = [];
        for (let j = 0; j < COLS; j++) {
            const u = -1 + (j / (COLS - 1)) * 2;
            const x = u * halfWidth(y);
            const yy = y - 0.06 * (1 - u * u) * smooth(-0.62, -0.88, y); // the chin curves under, not to a point
            row.push({ x, y: yy, z: depth(x, y), u });
        }
        mesh.push(row);
    }

    // living state
    const s = {
        open: 0, wide: 0, blink: 0, nextBlink: 2, blinkT: -1,
        gx: 0, gy: 0, tgx: 0, tgy: 0, nextLook: 1.5, yaw: 0, pitch: 0, roll: 0, scan: -1,
    };

    function animate(t, dt, o) {
        // lips follow the voice: open with loudness, wider on bright sounds ("ee"), rounder on dull ones ("oo")
        let wantOpen = 0, wantWide = 0;
        if (o.state === "speaking") {
            wantOpen = clamp((o.level - 0.04) * 1.7, 0, 1);
            if (o.bands && o.bands.length) {
                const n = o.bands.length, third = Math.max(1, Math.floor(n / 6));
                let lo = 0, hi = 0;
                for (let k = 0; k < third; k++) { lo += o.bands[k]; hi += o.bands[Math.floor(n / 2) - 1 - k] || 0; }
                wantWide = clamp(((hi - lo) / third) * 3, -1, 1);
            }
        }
        s.open += (wantOpen - s.open) * Math.min(1, dt * (wantOpen > s.open ? 28 : 14));
        s.wide += (wantWide - s.wide) * Math.min(1, dt * 10);

        // blinking
        s.nextBlink -= dt;
        if (s.nextBlink <= 0 && s.blinkT < 0) { s.blinkT = 0; s.nextBlink = 2.2 + Math.random() * 4 + (Math.random() < 0.2 ? -1.8 : 0); }
        if (s.blinkT >= 0) {
            s.blinkT += dt;
            s.blink = s.blinkT < 0.07 ? s.blinkT / 0.07 : s.blinkT < 0.16 ? 1 - (s.blinkT - 0.07) / 0.09 : 0;
            if (s.blinkT >= 0.16) { s.blinkT = -1; s.blink = 0; }
        }

        // where the eyes look
        s.nextLook -= dt;
        if (s.nextLook <= 0) {
            s.nextLook = o.state === "listening" ? 1.2 + Math.random() * 2 : 0.8 + Math.random() * 2.6;
            if (o.state === "thinking") { s.tgx = (Math.random() < 0.5 ? -1 : 1) * (0.4 + Math.random() * 0.4); s.tgy = 0.5 + Math.random() * 0.4; }
            else if (o.state === "listening" || o.state === "speaking") { s.tgx = (Math.random() - 0.5) * 0.35; s.tgy = (Math.random() - 0.5) * 0.2; }
            else { s.tgx = (Math.random() - 0.5) * 0.9; s.tgy = (Math.random() - 0.5) * 0.5; }
        }
        s.gx += (s.tgx - s.gx) * Math.min(1, dt * 14);
        s.gy += (s.tgy - s.gy) * Math.min(1, dt * 14);

        // head pose: a slow drift, following the eyes a little; nods slightly while talking
        const calm = o.reduceMotion ? 0.2 : 1;
        const tYaw = (0.03 * Math.sin(t * 0.31) + s.gx * 0.03) * calm;
        const tPitch = (0.04 * Math.sin(t * 0.23) - s.gy * 0.05 + (o.state === "speaking" ? o.level * 0.05 : 0)) * calm;
        const tRoll = (o.state === "listening" ? 0.02 : 0.01 * Math.sin(t * 0.19)) * calm;
        // a front-facing mask: keep turns small so its edges never show
        s.yaw += (clamp(tYaw, -0.05, 0.05) - s.yaw) * Math.min(1, dt * 2.5);
        s.pitch += (clamp(tPitch, -0.05, 0.05) - s.pitch) * Math.min(1, dt * 3);
        s.roll += (tRoll - s.roll) * Math.min(1, dt * 2);

        // a scan line sweeps down the face while thinking
        if (o.state === "thinking") { s.scan = s.scan < 0 || s.scan > 1.15 ? 0 : s.scan + dt * 0.45; }
        else s.scan = -1;
    }

    // face point after the jaw/lips move
    function deform(p) {
        let { x, y, z } = p;
        const ax = Math.abs(x);
        const lipZone = g2(x, y - MOUTH_Y, 0.3, 0.12);
        x *= 1 + s.wide * 0.1 * lipZone - s.open * 0.06 * lipZone * (s.wide < 0 ? 1 : 0);
        if (y < MOUTH_Y) {
            const wy = 1;
            const wx = 1 - smooth(0.45, 0.85, ax / (halfWidth(y) || 1));
            y -= s.open * 0.15 * wy * wx;
            z -= s.open * 0.03 * wy * wx;
        } else if (y < MOUTH_Y + 0.12) {
            y += s.open * 0.025 * (1 - (y - MOUTH_Y) / 0.12);
        }
        return { x, y, z };
    }

    function project(p, view) {
        const { cy: cY, sy, cp, sp, cr, sr, scale, cx, cyS, breathe } = view;
        // yaw (around y), then pitch (around x), then roll (in screen)
        let x = p.x * cY + p.z * sy, z = -p.x * sy + p.z * cY, y = p.y;
        const y2 = y * cp - z * sp; z = y * sp + z * cp; y = y2;
        const x2 = x * cr - y * sr; y = x * sr + y * cr; x = x2;
        const f = 7 / (7 - z); // a distant camera: little perspective, so the outline stays smooth
        return [cx + x * scale * f * breathe, cyS - y * scale * f * breathe, z];
    }

    // mouth outline: upper and lower lip edges for the dark opening
    function lipLine(lower, view) {
        const pts = [];
        const half = 0.19 * (1 + s.wide * 0.12) * (1 - s.open * 0.12 * (s.wide < 0 ? 1 : 0));
        for (let k = 0; k <= 16; k++) {
            const u = -1 + (k / 16) * 2;
            const x = u * half;
            const bow = 1 - u * u;
            const cupid = 0.008 * Math.cos(u * 5.5) * bow;   // the dip in the middle of the upper lip
            const y = lower ? MOUTH_Y - s.open * 0.12 * bow ** 0.6 - 0.004 * bow
                : MOUTH_Y + s.open * 0.035 * bow ** 0.7 + cupid * (0.4 + s.open) - 0.006 * u * u;
            pts.push(project({ x, y, z: depth(x, MOUTH_Y) + 0.01 }, view));
        }
        return pts;
    }

    function eye(ctx, side, view, rgb, alpha) {
        const ex = 0.29 * side, ey = 0.17;
        const ez = depth(ex, ey) + 0.05;
        const open = 1 - s.blink;
        // almond outline
        const top = [], bot = [];
        for (let k = 0; k <= 14; k++) {
            const u = -1 + (k / 14) * 2;
            const x = ex + u * 0.12;
            const h = 0.055 * (1 - u * u) ** 0.9;
            top.push(project({ x, y: ey + h * open + 0.004 * (1 - open), z: ez }, view));
            bot.push(project({ x, y: ey - h * 0.75 * open, z: ez }, view));
        }
        ctx.beginPath();
        top.forEach(([X, Y], k) => (k ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y)));
        for (let k = bot.length - 1; k >= 0; k--) ctx.lineTo(bot[k][0], bot[k][1]);
        ctx.closePath();
        ctx.fillStyle = `rgba(0,8,16,${0.55 * alpha})`;
        ctx.fill();
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = `rgba(${rgb},${0.85 * alpha})`;
        ctx.shadowBlur = 12;
        ctx.shadowColor = `rgba(${rgb},0.9)`;
        ctx.stroke();
        if (open > 0.25) {
            // iris + pupil, clipped by the lids
            ctx.save();
            ctx.clip();
            const [ix, iy] = project({ x: ex + s.gx * 0.045, y: ey + s.gy * 0.025, z: ez + 0.01 }, view);
            const [rx] = project({ x: ex + s.gx * 0.045 + 0.042, y: ey, z: ez }, view);
            const r = Math.abs(rx - ix);
            const g = ctx.createRadialGradient(ix, iy, 0, ix, iy, r);
            g.addColorStop(0, `rgba(255,255,255,${0.95 * alpha})`);
            g.addColorStop(0.35, `rgba(${rgb},${0.95 * alpha})`);
            g.addColorStop(1, `rgba(${rgb},${0.25 * alpha})`);
            ctx.beginPath();
            ctx.arc(ix, iy, r, 0, Math.PI * 2);
            ctx.fillStyle = g;
            ctx.fill();
            ctx.beginPath();
            ctx.arc(ix, iy, r * 0.38, 0, Math.PI * 2);
            ctx.fillStyle = `rgba(0,12,24,${0.8 * alpha})`;
            ctx.fill();
            ctx.beginPath();
            ctx.arc(ix - r * 0.3, iy - r * 0.35, r * 0.14, 0, Math.PI * 2);
            ctx.fillStyle = `rgba(255,255,255,${0.9 * alpha})`;
            ctx.fill();
            ctx.restore();
        }
        ctx.shadowBlur = 0;
    }

    function draw(ctx, cx, cy, size, t, dt, o) {
        animate(t, dt, o);
        const rgb = `${o.color[0] | 0},${o.color[1] | 0},${o.color[2] | 0}`;
        const alpha = o.state === "muted" ? 0.45 : o.state === "error" ? 0.6 + 0.4 * Math.random() : 1;
        const view = {
            // seen from slightly above, so the nose, lips and brow show in the mesh
            cy: Math.cos(s.yaw), sy: Math.sin(s.yaw), cp: Math.cos(s.pitch + 0.1), sp: Math.sin(s.pitch + 0.1),
            cr: Math.cos(s.roll), sr: Math.sin(s.roll), scale: size, cx, cyS: cy - size * 0.02,
            breathe: 1 + (o.reduceMotion ? 0 : 0.006 * Math.sin(t * 1.4)),
        };
        const pts = mesh.map((row) => row.map((p) => project(deform(p), view)));

        ctx.save();
        // haze behind the head
        const haze = ctx.createRadialGradient(cx, cy, size * 0.1, cx, cy, size * 1.3);
        haze.addColorStop(0, `rgba(${rgb},${0.16 * alpha})`);
        haze.addColorStop(1, `rgba(${rgb},0)`);
        ctx.fillStyle = haze;
        ctx.fillRect(cx - size * 1.4, cy - size * 1.4, size * 2.8, size * 2.8);

        // faint glass surface inside the outline
        const outline = new Path2D();
        const faceRows = pts;
        faceRows.forEach((r, i) => (i ? outline.lineTo(r[0][0], r[0][1]) : outline.moveTo(r[0][0], r[0][1])));
        for (let i = faceRows.length - 1; i >= 0; i--) outline.lineTo(faceRows[i][COLS - 1][0], faceRows[i][COLS - 1][1]);
        outline.closePath();
        const glass = ctx.createRadialGradient(cx - size * 0.15, cy - size * 0.25, size * 0.05, cx, cy, size * 1.1);
        glass.addColorStop(0, `rgba(${rgb},${0.13 * alpha})`);
        glass.addColorStop(1, `rgba(${rgb},${0.03 * alpha})`);
        ctx.fillStyle = glass;
        ctx.fill(outline);

        ctx.globalCompositeOperation = "lighter";
        // light each line by which way the surface faces (front light + a holographic rim glow),
        // then draw the lines in a few brightness groups so it stays fast
        const L = [-0.22, 0.38, 0.9];
        const lit = pts.map((row, i) => row.map((P, j) => {
            const a = pts[Math.max(0, i - 1)][j], b = pts[Math.min(ROWS - 1, i + 1)][j];
            const c = row[Math.max(0, j - 1)], e = row[Math.min(COLS - 1, j + 1)];
            const tx = [e[0] - c[0], -(e[1] - c[1]), (e[2] - c[2]) * size];
            const ty = [b[0] - a[0], -(b[1] - a[1]), (b[2] - a[2]) * size];
            let n = [tx[1] * ty[2] - tx[2] * ty[1], tx[2] * ty[0] - tx[0] * ty[2], tx[0] * ty[1] - tx[1] * ty[0]];
            const len = Math.hypot(n[0], n[1], n[2]) || 1;
            n = n.map((v) => v / len);
            if (n[2] < 0) n = n.map((v) => -v);
            const diffuse = Math.max(0, n[0] * L[0] + n[1] * L[1] + n[2] * L[2]);
            const rim = (1 - n[2]) ** 2;
            const y0 = mesh[i][j].y;
            const fade = 1 - 0.35 * smooth(-0.72, -0.9, y0);           // softer under the chin
            const scanB = s.scan >= 0 ? 0.9 * gauss(y0 - (1.1 - s.scan * 2.4), 0.06) : 0;
            return clamp((0.16 + 0.75 * diffuse ** 1.4 + 0.35 * rim + scanB) * fade, 0, 1.4);
        }));
        const BUCKETS = 7;
        const paths = Array.from({ length: BUCKETS }, () => new Path2D());
        const seg = (P, Q, v) => {
            const k = Math.min(BUCKETS - 1, Math.floor((v / 1.4) * BUCKETS));
            if (v < 0.03) return;
            paths[k].moveTo(P[0], P[1]);
            paths[k].lineTo(Q[0], Q[1]);
        };
        for (let i = 0; i < ROWS; i++) for (let j = 0; j < COLS; j++) {
            if (j + 1 < COLS) seg(pts[i][j], pts[i][j + 1], (lit[i][j] + lit[i][j + 1]) / 2);
            if (i + 1 < ROWS) seg(pts[i][j], pts[i + 1][j], (lit[i][j] + lit[i + 1][j]) / 2);
        }
        const glowW = Math.max(2.2, size * 0.014), lineW = Math.max(0.6, size * 0.0042);
        for (let k = 0; k < BUCKETS; k++) {
            const v = ((k + 0.5) / BUCKETS) * 1.4;
            ctx.lineWidth = glowW;
            ctx.strokeStyle = `rgba(${rgb},${0.15 * v * alpha})`;
            ctx.stroke(paths[k]);
            ctx.lineWidth = lineW;
            ctx.strokeStyle = `rgba(${Math.min(255, o.color[0] + 90 * v) | 0},${Math.min(255, o.color[1] + 50 * v) | 0},${Math.min(255, o.color[2] + 20 * v) | 0},${Math.min(1, 0.78 * v) * alpha})`;
            ctx.stroke(paths[k]);
        }
        // grid points where the face catches the light
        ctx.fillStyle = `rgba(220,250,255,${0.7 * alpha})`;
        ctx.beginPath();
        const d = Math.max(1, size * 0.006);
        for (let i = 0; i < ROWS; i++) for (let j = 0; j < COLS; j++) {
            if (lit[i][j] > 0.75) ctx.rect(pts[i][j][0] - d / 2, pts[i][j][1] - d / 2, d, d);
        }
        ctx.fill();
        ctx.globalCompositeOperation = "source-over";

        // mouth opening
        const up = lipLine(false, view), lo = lipLine(true, view);
        if (s.open > 0.04) {
            ctx.beginPath();
            up.forEach(([X, Y], k) => (k ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y)));
            for (let k = lo.length - 1; k >= 0; k--) ctx.lineTo(lo[k][0], lo[k][1]);
            ctx.closePath();
            ctx.fillStyle = `rgba(0,6,14,${0.85 * alpha})`;
            ctx.fill();
        }
        ctx.lineWidth = Math.max(1, size * 0.007);
        ctx.strokeStyle = `rgba(${rgb},${(0.55 + 0.4 * Math.min(1, s.open * 4)) * alpha})`;
        ctx.shadowBlur = 10;
        ctx.shadowColor = `rgba(${rgb},0.9)`;
        [up, lo].forEach((line, n) => {
            if (n === 1 && s.open <= 0.04) return;
            ctx.beginPath();
            line.forEach(([X, Y], k) => (k ? ctx.lineTo(X, Y) : ctx.moveTo(X, Y)));
            ctx.stroke();
        });
        ctx.shadowBlur = 0;

        eye(ctx, -1, view, rgb, alpha);
        eye(ctx, 1, view, rgb, alpha);
        ctx.restore();
    }

    window.ZolaHolo = { draw, _state: s };
})();
