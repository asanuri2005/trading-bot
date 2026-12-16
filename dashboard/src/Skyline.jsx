import React, { memo, useEffect, useRef } from "react";

// Each canvas covers just the part it paints, in a 1440 × 420 scene.
// Layer order puts the sun behind the buildings and the bridge in front.
const planes = {
  air: [0, 0, 1440, 420],
  dusk: null,
  sun: [815, 0, 426, 420],
  city: [0, 80, 1440, 260],
  lit: [0, 80, 1440, 260],
  water: [0, 138, 1440, 282],
  gulls: [710, 100, 150, 60],
  grain: [0, 0, 1440, 420],
};

export const Skyline = memo(function Skyline() {
  const host = useRef(null);
  useEffect(() => draw(host.current), []);
  return <div className="sky" aria-hidden="true" ref={host}>
    {Object.entries(planes).map(([name, bounds]) =>
      <div className={name} key={name}>{bounds && <canvas />}</div>)}
  </div>;
});

function draw(host) {
  // A fixed seed keeps windows, clouds and reflections identical on every visit.
  let seed = 73832;
  const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
  const range = (a, b) => a + (b - a) * random();
  const scale = Math.min(1.8, Math.max(1, host.clientWidth * window.devicePixelRatio / 1440));
  const canvases = Array.from(host.querySelectorAll("canvas"));
  if (!window.Path2D || canvases.some(canvas => !canvas.getContext("2d"))) return;
  let ctx;
  function layer(name) {
    const canvas = host.querySelector("." + name + " canvas");
    const [x, y, width, height] = planes[name];
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    Object.assign(canvas.style, {
      left: x / 1440 * 100 + "%", top: y / 420 * 100 + "%",
      width: width / 1440 * 100 + "%", height: height / 420 * 100 + "%",
    });
    ctx = canvas.getContext("2d");
    ctx.scale(canvas.width / width, canvas.height / height);
    ctx.translate(-x, -y);
  }
  const rect = (x, y, w, h, paint) => {
    ctx.fillStyle = paint;
    ctx.fillRect(x, y, w, h);
  };
  const color = (grad, stops) => {
    stops.forEach(([k, paint]) => grad.addColorStop(k, paint));
    return grad;
  };
  const path = (d, paint, w = 0) => {
    const p = new Path2D(d);
    if (w) {
      ctx.strokeStyle = paint;
      ctx.lineWidth = w;
      ctx.stroke(p);
    } else {
      ctx.fillStyle = paint;
      ctx.fill(p, "evenodd");
    }
  };
  const disk = (x, y, rad, paint) => {
    ctx.fillStyle = paint;
    ctx.beginPath();
    ctx.arc(x, y, rad, 0, 2 * Math.PI);
    ctx.fill();
  };
  const gradient = (a, b, stops) => color(ctx.createLinearGradient(0, a, 0, b), stops);

  layer("air");
  rect(0, 0, 1440, 420, gradient(0, 340, [[0, "#abb8de"], [.43, "#ffc3bc"], [.78, "#ff9569"], [1, "#ffba73"]]));
  rect(0, 0, 1440, 420, color(ctx.createRadialGradient(210, 86, 0, 210, 86, 980), [[0, "#ffebdc"], [.46, "#ffe3cfdf"], [1, "#fff2d000"]]));
  for (let k = 0; k < 29; k++) {
    const x = range(520, 1560),
      y = range(76, 290),
      w = range(25, 260);
    for (let j = 0; j < 20; j++) {
      const p = random();
      rect(x - w * p, y + range(-3, 4) + p * range(0, 7), w * range(.05, .43), range(.4, 2), "#fff3ce26");
    }
  }

  layer("sun");
  const sx = 1028,
    sy = 217;
  disk(sx, sy, 211, color(ctx.createRadialGradient(sx, sy, 56, sx, sy, 211), [[0, "#ffde82ee"], [.55, "#ffb05e64"], [1, "#ff8f4600"]]));
  disk(sx, sy, 77, gradient(140, 294, [[0, "#fffbe3"], [.6, "#ffeab1"], [1, "#ffd17c"]]));
  for (let i = 0; i < 18; i++) rect(range(914, 1080), range(226, 278), range(20, 143), range(.4, 2.3), "#ff9d6244");

  layer("city");
  const lights = [];
  function tower(x, y, w, hue, detail = 0) {
    const h = 336 - y;
    rect(x, y, w, h, hue);
    rect(x, y, w * .24, h, "#ffac802e");
    rect(x, y, w, 1, "#ffd69a6b");
    if (random() < .58) rect(x + w * .13, y - 4, w * .5, 5, hue);
    if (random() < .28) rect(x + w * .4, y - range(3, 13), .9, 16, hue);
    if (!detail) return;
    for (let i = x + 1.7; i < x + w - 1; i += 3.35) {
      if (detail === 2) rect(i, y + 2, 1, h - 2, "#0c193433");
      for (let j = y + 4; j < 333; j += 4.7) {
        if (random() < .48) rect(i, j, 1.5, 1.9, "#ffe9c526");
        if (random() < .23) lights.push([i, j, random()]);
      }
    }
  }
  for (let k = 0; k < 3; k++) for (let x = -30; x < 1460;) {
    const w = range(6, 27),
      amp = x < 682 ? .09 + .095 * (1 - Math.max(0, Math.min(1, x / 236))) : x < 835 ? .28 + (x - 682) / 320 : x > 943 && x < 1112 ? .47 : 1;
    const y = 336 - amp * range(25, 119 - k * 20) - range(3, 15);
    tower(x, y, w, ["#ce7480", "#a45b72", "#684765"][k], k === 2);
    x += w * range(.6, 1);
  }
  // Setbacks and spires on the Deco towers.
  function spire(x, y, w, paint, s) {
    tower(x, y + 36, w, paint, 2);
    tower(x + w * .12, y + 21, w * .76, paint, 2);
    tower(x + w * .21, y + 11, w * .58, paint, 2);
    tower(x + w * .32, y, w * .36, paint, 1);
    rect(x + w * .44, y - 12, w * .12, 13, paint);
    rect(x + w * .5, y - 12 - s, 1.2, s + 15, paint);
    disk(x + w * .5, y - 12 - s, 1.1, "#ff6246");
  }
  tower(727, 258, 23, "#784760", 1);
  tower(764, 209, 22, "#7e5067", 2);
  tower(819, 230, 40, "#663d59", 2);
  spire(875, 171, 41, "#613852", 35);
  tower(933, 230, 21, "#81425a", 2);
  tower(1088, 214, 27, "#7e435c", 2);
  tower(1127, 178, 24, "#734461", 2);
  tower(1160, 204, 34, "#493451", 2);
  spire(1201, 132, 56, "#392c4b", 31);
  tower(1252, 217, 32, "#503452", 2);
  tower(1294, 159, 26, "#49375d", 2);
  tower(1360, 197, 47, "#302947", 2);
  tower(1405, 122, 43, "#362747", 2);
  for (let x = -30; x < 1460;) {
    const w = range(10, 43);
    tower(x, 336 - range(6, x < 760 ? 14 : x > 1100 ? 69 : 41), w, random() < .6 ? "#2b2847" : "#443250", 1);
    x += w - .7;
  }
  rect(0, 312, 1440, 25, gradient(312, 337, [[0, "#191c3700"], [1, "#171d38"]]));

  layer("lit");
  lights.forEach(([x, y, p]) => rect(x, y, 1.75, 2, p < .45 ? "#ffe7b2" : "#ffa567bf"));

  layer("water");
  rect(0, 336, 1440, 84, gradient(336, 420, [[0, "#835779"], [.18, "#4e3e65"], [.55, "#252749"], [1, "#10172b"]]));
  for (let j = 0; j < 2300; j++) {
    const x = range(0, 1440),
      v = random(),
      y = 336 + v * 80;
    ctx.globalAlpha = (1 - v) * range(.1, .85);
    rect(x, y, range(2, 21 + 32 * v), range(.35, 1.7), Math.abs(x - 1020) < range(15, 118) ? "#ffad75" : random() < .27 ? "#df8b91" : "#171936");
  }
  ctx.globalAlpha = 1;
  for (let j = 0; j < 320; j++) {
    const x = range(0, 1440),
      y = range(334, 337);
    rect(x, y, range(.5, 2), 1.3, "#ffcc8c");
  }
  // Suspension cables, stone piers, lamps and deck, all on the same moving plane.
  const iron = "#151c35";
  function pier(x, y, scale) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    const arch = u => "M" + u + " 180v-140q0-10 6-14q6 4 6 14v140Z";
    path("M-25 190l4-172h-2v-5h2V4h6V1h3v3h22v-3h3v3h7v9h3v5h-2l4 172Z" + arch(-15) + arch(3), iron);
    rect(-22, 13, 44, 1, "#ffad7b");
    rect(-21, 5, 1.4, 120, "#ffa980");
    rect(-28, 176, 56, 20, iron);
    rect(1, -10, 1, 16, iron);
    path("M2-10l13 2-5 2-8 1Z", "#a94443");
    ctx.restore();
  }
  const deck = x => 320 - (x - 692) * .084;
  for (const [start, end, a, b, h] of [[624, 810, 326, 262, 14], [810, 1334, 262, 160, 69], [1334, 1480, 160, 244, 13]]) {
    const fall = x => {
      const u = (x - start) / (end - start);
      return a + (b - a) * u + 4 * u * (1 - u) * h;
    };
    for (let x = start; x < end; x += 6) if (fall(x) < deck(x)) rect(x, fall(x), .74, deck(x) - fall(x), iron);
    for (const offset of [0, 4]) {
      const mid = (a + b) / 2 + 2 * h + offset;
      path(`M${start} ${a + offset} Q${(start + end) / 2} ${mid} ${end} ${b + offset}`, iron, 1.4);
    }
  }
  path("M620 325L1445 256V269L620 331Z", iron);
  path("M620 323L1445 254", iron, 1.6);
  for (let x = 621; x < 1460; x += 8) {
    rect(x, deck(x) - 2, 1.6, 6, iron);
    if (x % 24 === 5) {
      rect(x, deck(x) - 9, .9, 11, iron);
      disk(x, deck(x) - 9, 1.4, "#ffd69e");
    }
  }
  pier(810, 257, .43);
  pier(1334, 151, 1);
  // Small passenger ferry with a wake.
  path("M482 359h85l-9 6h-65ZM497 359v-8h53v8ZM508 351v-5h16v5ZM533 351v-3h8v3Z", iron);
  for (let x = 499; x < 549; x += 4) rect(x, 353, 2.4, 2, "#ffc495");
  rect(515, 339, 1, 8, iron);
  rect(555, 364, 95, 1, "#f8b4ab9c");

  layer("gulls");
  for (const [x, y, s] of [[776, 129, 1], [747, 145, .67], [810, 136, .55], [838, 117, .73], [729, 122, .49]]) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);
    path("M-12-4Q-4-4 0 1Q4-5 12-5Q4-2 0 4Q-5-2-12-4", "#342a49");
    ctx.restore();
  }

  layer("grain");
  const noise = ctx.createImageData(380, 310);
  for (let i = 0; i < noise.data.length; i += 4) {
    noise.data[i] = noise.data[i + 1] = noise.data[i + 2] = random() > .5 ? 255 : 0;
    noise.data[i + 3] = random() * 18;
  }
  for (let x = 0; x < ctx.canvas.width; x += 380) for (let y = 0; y < ctx.canvas.height; y += 310) ctx.putImageData(noise, x, y);
}
