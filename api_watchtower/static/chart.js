"use strict";

/** Latency line chart with outage marks, a crosshair and a tooltip. */
function latencyChart(buckets, { limit = 0, formatTime }) {
  const WIDTH = 1100, HEIGHT = 240, LEFT = 52, RIGHT = 12, TOP = 14, BOTTOM = 42;
  const NAMESPACE = "http://www.w3.org/2000/svg";
  const svgNode = (tag, attributes = {}, text = "") => {
    const node = document.createElementNS(NAMESPACE, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    node.textContent = text;
    return node;
  };

  const root = document.createElement("div");
  root.className = "chart";
  const values = buckets.map((bucket) => bucket.average_ms).filter((value) => value !== null);
  if (!values.length && !buckets.some((bucket) => bucket.checks)) {
    root.textContent = "No checks in this period yet.";
    root.classList.add("muted");
    return root;
  }

  // Round tick values: 1, 2 or 5 times a power of ten.
  const peak = Math.max(...values, limit, 1) * 1.05;
  const power = 10 ** Math.floor(Math.log10(peak / 4));
  const step = [1, 2, 5, 10].map((n) => n * power).find((n) => peak / n <= 4);
  const top = Math.ceil(peak / step) * step;
  const slot = (WIDTH - LEFT - RIGHT) / buckets.length;
  const x = (index) => LEFT + slot * (index + 0.5);
  const y = (value) => TOP + (HEIGHT - TOP - BOTTOM) * (1 - value / top);
  const base = y(0);

  const svg = svgNode("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: "img", "aria-label": "Average latency over time" });
  for (let value = 0; value <= top + step / 2; value += step) {
    svg.append(svgNode("line", { class: value ? "grid" : "axis", x1: LEFT, x2: WIDTH - RIGHT, y1: y(value), y2: y(value) }));
    svg.append(svgNode("text", { x: LEFT - 8, y: y(value) + 4, "text-anchor": "end" }, value.toLocaleString("en")));
  }
  for (const [index, anchor] of [[0, "start"], [Math.floor(buckets.length / 2), "middle"], [buckets.length - 1, "end"]]) {
    svg.append(svgNode("text", { x: anchor === "start" ? LEFT : anchor === "end" ? WIDTH - RIGHT : x(index), y: HEIGHT - 6, "text-anchor": anchor }, formatTime(buckets[index].start)));
  }

  // Break the line where there is no measurement instead of drawing through it.
  const runs = [];
  buckets.forEach((bucket, index) => {
    if (bucket.average_ms === null) return;
    if (index && buckets[index - 1].average_ms !== null) runs[runs.length - 1].push(index);
    else runs.push([index]);
  });
  for (const run of runs) {
    const points = run.map((index) => `${x(index)},${y(buckets[index].average_ms)}`);
    if (run.length === 1) {
      svg.append(svgNode("circle", { class: "dot", r: 4, cx: x(run[0]), cy: y(buckets[run[0]].average_ms) }));
      continue;
    }
    svg.append(svgNode("path", { class: "area", d: `M${x(run[0])},${base} L${points.join(" L")} L${x(run[run.length - 1])},${base} Z` }));
    svg.append(svgNode("polyline", { class: "line", points: points.join(" ") }));
  }
  if (limit) {
    svg.append(svgNode("line", { class: "limit", x1: LEFT, x2: WIDTH - RIGHT, y1: y(limit), y2: y(limit) }));
    svg.append(svgNode("text", { x: LEFT + 6, y: y(limit) - 6 }, `Slow above ${limit} ms`));
  }
  buckets.forEach((bucket, index) => {
    if (bucket.failed) svg.append(svgNode("rect", { class: "outage", x: x(index) - slot / 2 + 1, width: slot - 2, y: base + 5, height: 6, rx: 1 }));
  });

  const cross = svgNode("line", { class: "cross", y1: TOP, y2: base, visibility: "hidden" });
  const dot = svgNode("circle", { class: "dot", r: 4, visibility: "hidden" });
  svg.append(cross, dot);
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  root.append(svg, tip);

  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const position = ((event.clientX - box.left) / box.width) * WIDTH;
    const index = Math.min(Math.max(Math.floor((position - LEFT) / slot), 0), buckets.length - 1);
    const bucket = buckets[index];
    cross.setAttribute("x1", x(index));
    cross.setAttribute("x2", x(index));
    cross.setAttribute("visibility", "visible");
    dot.setAttribute("visibility", bucket.average_ms === null ? "hidden" : "visible");
    if (bucket.average_ms !== null) {
      dot.setAttribute("cx", x(index));
      dot.setAttribute("cy", y(bucket.average_ms));
    }
    const value = document.createElement("b");
    value.textContent = bucket.average_ms === null ? "No successful check" : `${Math.round(bucket.average_ms).toLocaleString("en")} ms`;
    tip.replaceChildren(value, `${formatTime(bucket.start)}, ${bucket.checks} checks, ${bucket.failed} failed`);
    tip.hidden = false;
    const left = (x(index) / WIDTH) * box.width;
    tip.style.left = left > box.width / 2 ? "auto" : `${left + 12}px`;
    tip.style.right = left > box.width / 2 ? `${box.width - left + 12}px` : "auto";
  });
  svg.addEventListener("pointerleave", () => {
    tip.hidden = true;
    cross.setAttribute("visibility", "hidden");
    dot.setAttribute("visibility", "hidden");
  });
  return root;
}
