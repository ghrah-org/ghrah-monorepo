import { h } from "vue";

const glyphs = {
  launcher: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  tray: "M3 14l3-9h12l3 9v5H3z M3 14h5l2 2h4l2-2h5",
  pin: "M9 4h10l-1 3-2 1-1 5 2 2H6l2-2 2-6z M11 15l-2 6",
  sliders: "M4 7h5m6 0h5M4 17h9m6 0h1M12 4a3 3 0 1 0 .01 6A3 3 0 0 0 12 4M16 14a3 3 0 1 0 .01 6A3 3 0 0 0 16 14",
  close: "M6 6l12 12M6 18L18 6",
  minimize: "M5 17h14",
  newWindow: "M3 4h18v16H3z M3 8h18 M9 14h6 M12 11v6",
  maximize: "M5 5h14v14H5z",
  restore: "M4 8h12v12H4z M8 8V4h12v12h-4",
  logo: "M2 18 9 5l4 7 3-5 6 11H2z M9 18l4-6",
  search: "M17 10a7 7 0 1 0-14 0 7 7 0 0 0 14 0z M15 15l6 6",
  exit: "M10 4H4v16h6M10 12h11m-4-4 4 4-4 4",
};

export function icon(name: keyof typeof glyphs) {
  return h("svg", { viewBox: "0 0 24 24", width: 18, height: 18, fill: "none",
    "aria-hidden": "true", stroke: "currentColor", "stroke-width": 1.8,
    "stroke-linecap": "round", "stroke-linejoin": "round" }, [h("path", { d: glyphs[name] })]);
}

function gradient(id: string, colors: string[]) {
  return h("linearGradient", { id, x2: 0, y2: 1 }, colors.map((color, i) =>
    h("stop", { offset: i / (colors.length - 1), "stop-color": color })));
}

const scenes = [
  ["#225977", "#92c5ca", "#ffcf9e", "#4f8391", "#236076", "#153f59", "#112b43"],
  ["#454378", "#c293b6", "#ffc496", "#a65d7e", "#654576", "#3c3156", "#211f3e"],
  ["#071a36", "#245582", "#87b4ba", "#345679", "#183757", "#112947", "#081b2c"],
] as const;

function trees(fill: string, start: number, end: number, base: number, slope: number) {
  const shapes = [];
  for (let x = start; x < end; x += 8) {
    const y = base + (x - start) * slope;
    const height = 18 + Math.abs(Math.sin(x * 1.74) * Math.cos(x * .038)) * 58;
    shapes.push("M" + x + " " + (y - height) + "l-11 " + (height + 10) + "h22Z");
  }
  return h("path", { d: shapes.join(" "), fill });
}

export function landscape(index: number) {
  const [sky, haze, dusk, far, mid, near, shore] = scenes[index] ?? scenes[0];
  const path = (d: string, fill: string) => h("path", { d, fill });
  const sun = index === 2 ? "#ecfffb" : "#fff2c1";
  return h("svg", { class: "obs-landscape", viewBox: "0 0 1600 900",
    preserveAspectRatio: "xMidYMid slice", "aria-hidden": "true" }, [
    h("defs", [
      gradient("obs-sky", [sky, haze, dusk]), gradient("obs-lake", [dusk, mid, near]),
      gradient("obs-far", [far, haze]), gradient("obs-mid", [mid, far]),
    ]),
    h("rect", { width: 1600, height: 520, fill: "url(#obs-sky)" }),
    ...[156, 109, 68].map(r => h("circle", { cx: 986, cy: 346, r, fill: sun, opacity: r === 68 ? 1 : .09 })),
    path("M0 274L176 347 248 329 402 406 560 360 614 388 677 379 788 428 856 416 991 469 1217 369 1321 382 1490 292 1600 326V530H0Z", "url(#obs-far)"),
    path("M0 289L175 308 293 371 435 396 622 457 763 473 841 508 974 488 1108 479 1240 426 1330 436 1600 331V536H0Z", "url(#obs-mid)"),
    h("rect", { y: 518, width: 1600, height: 382, fill: "url(#obs-lake)" }),
    ...Array.from({ length: 41 }, (_, i) => h("ellipse", {
      cx: 986 + Math.sin(i * 13) * (i + 8), cy: 520 + i * i / 7, rx: 4 + (i * 37) % 79,
      ry: 1.2, fill: sun, opacity: .54 - i / 75,
    })),
    path("M0 349Q270 476 427 481L556 508 757 531 227 548 0 575ZM1600 400L1415 464 1348 470 1258 509 1080 531 1600 559Z", near),
    path("M0 437L130 497 181 503 293 554 532 606 0 672ZM1600 508L1458 552 1380 597 1277 618 1182 666 1600 727Z", shore),
    path("M0 576L231 636 365 698 552 740 657 798 821 842 1313 789 1448 694 1600 625V900H0Z", shore),
    trees(shore, 0, 120, 437, .46),
    trees(shore, 1458, 1600, 552, -.31),
    trees(shore, 0, 231, 576, .26),
    trees(shore, 1448, 1600, 694, -.45),
    h("g", { stroke: near, fill: "none", "stroke-width": 2.5 }, [
      h("path", { d: "M698 245q13 0 20 8 6-11 23-14M762 217q10 0 14 6 6-9 18-10M670 207q8 1 12 6 4-8 14-9" }),
    ]),
  ]);
}
