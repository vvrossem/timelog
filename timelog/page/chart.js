"use strict";
// the chart: lanes, bars, zoom and its tooltip

// --- the chart -----------------------------------------------------------------------------------

function ticks(start, end, inner) {
  const steps = [5, 10, 15, 30, 60, 120];
  const step = steps.find((m) => (inner * m * 60000) / (end - start) >= 48) || 120;
  const first = new Date(start);
  first.setMinutes(0, 0, 0);
  const out = [];
  for (let t = first.getTime(); t <= end; t += step * 60000) if (t >= start) out.push(t);
  return { out, label: (t) => (step < 60 ? hm(t) : String(new Date(t).getHours()).padStart(2, "0")) };
}

function setZoom(next) {
  hideChartTooltip();
  zoom = next;
  drawChart();
  drawGroups();
}

function hideChartTooltip() {
  $("chart-tooltip").hidden = true;
}

function positionChartTooltip(x, y) {
  const tooltip = $("chart-tooltip");
  const margin = 8;
  const rect = tooltip.getBoundingClientRect();
  tooltip.style.left = `${Math.max(margin, Math.min(x + 12, window.innerWidth - rect.width - margin))}px`;
  tooltip.style.top = `${Math.max(margin, Math.min(y + 12, window.innerHeight - rect.height - margin))}px`;
}

function sourceLabel(entry) {
  return entry.source === "manual" ? "added by you" : "no activity sources";
}

// what you changed of an entry, as the chart marks it
function changeLabel(entry) {
  return entry.source === "manual" ? "added by you" : entry.given ? "card given by you" : "";
}

function showChartTooltip(entry, event, target) {
  const tooltip = $("chart-tooltip");
  const source = entry.sources || sourceLabel(entry);
  let label = `${entry.task}, ${laneName(entry.lane)}, ${hhmm(entry.start)}-${hhmm(entry.end)}, ${entry.minutes} min, ${source}`;
  tooltip.replaceChildren(
    el("strong", {}, entry.task),
    el("span", { class: "dim" }, `${hhmm(entry.start)}-${hhmm(entry.end)} · ${entry.minutes} min`),
    el("span", { class: "dim" }, `${laneName(entry.lane)} · ${source}`),
  );
  if (entry.given) {
    tooltip.append(el("span", { class: "dim" }, "Card given by you"));
    label += ", card given by you";
  }
  if (entry.comment) {
    tooltip.append(el("span", { class: "dim" }, `Comment: ${entry.comment}`));
    label += `, comment: ${entry.comment}`;
  }
  target.setAttribute("aria-label", label);
  tooltip.hidden = false;
  if (event) positionChartTooltip(event.clientX, event.clientY);
  else {
    const rect = target.getBoundingClientRect();
    positionChartTooltip(rect.left + rect.width / 2, rect.top + rect.height / 2);
  }
}

function drawChart() {
  hideChartTooltip();
  const box = $("chart");
  box.replaceChildren();
  if (!view.bounds) {
    box.append(el("div", { class: "empty" }, "Nothing recorded that day."));
    return;
  }
  const { start, end } = range();
  $("range").textContent = zoom ? `${hm(start)}-${hm(end)}` : "whole day";
  $("zoom-out").disabled = !zoom;
  const labelW = 170, rowH = 26, rowGap = 8, top = 22;
  const width = Math.max(box.clientWidth, 640);
  const inner = width - labelW - 8;
  const x = (iso) => labelW + Math.min(Math.max((Date.parse(iso) - start) / (end - start), 0), 1) * inner;
  const timeAt = (px) => start + (Math.min(Math.max(px - labelW, 0), inner) / inner) * (end - start);
  const rows = view.lanes.filter((lane) => lane === "you" || view.entries.some((e) => e.lane === lane && inRange(e)));
  const height = top + rows.length * (rowH + rowGap);
  const svg = el("svg:svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "The day's lanes" });
  // time you added: stripes over the bar
  const defs = el("svg:defs");
  const hatch = el("svg:pattern", { id: "added-hatch", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  hatch.append(el("svg:rect", { width: 2.5, height: 6, class: "hatch" }));
  defs.append(hatch);
  svg.append(defs);
  svg.append(el("svg:rect", { x: labelW, y: 0, width: inner, height, class: "plot", style: "fill: transparent" }));
  const { out, label } = ticks(start, end, inner);
  for (const t of out) {
    const px = labelW + ((t - start) / (end - start)) * inner;
    svg.append(el("svg:line", { x1: px, x2: px, y1: top - 4, y2: height, class: "grid", "pointer-events": "none" }));
    svg.append(el("svg:text", { x: px, y: 12, "text-anchor": "middle" }, label(t)));
  }
  let from = null, brush = null, dragged = false;
  rows.forEach((lane, i) => {
    const y = top + i * (rowH + rowGap);
    // an agent's lane: its logo, then its session's title
    const logo = laneLogo(lane, 14, { x: 0, y: y + rowH / 2 - 7 });
    const name = logo ? view.agents[lane].title || lane : laneName(lane);
    const label = el("svg:text", { x: logo ? 19 : 0, y: y + rowH / 2 + 4, class: "lane-label" }, name);
    label.append(el("svg:title", {}, laneName(lane)));
    svg.append(...[logo, label].filter(Boolean));
    if (lane === "you") {
      for (const a of view.away.filter(inRange)) {
        const r = el("svg:rect", { x: x(a.start), y: y + rowH / 2 - 3, width: Math.max(x(a.end) - x(a.start), 1),
                                   height: 6, rx: 2, style: "fill: var(--away)", class: faded("away") ? "faded" : "" });
        r.append(el("svg:title", {}, `away ${hhmm(a.start)}-${hhmm(a.end)}`));
        svg.append(r);
      }
      for (const g of view.gaps.filter(inRange)) {
        const r = el("svg:rect", { x: x(g.start) + 0.75, y: y + 0.75, width: Math.max(x(g.end) - x(g.start) - 1.5, 1),
                                   height: rowH - 1.5, rx: 3, class: "gapmark" + (faded("gap") ? " faded" : ""),
                                   style: "fill: transparent; stroke: var(--todo); stroke-width: 1.5; stroke-dasharray: 4 3" });
        if (g.question !== null) {
          r.setAttribute("role", "button");
          r.setAttribute("tabindex", "0");
          r.setAttribute("aria-label", `Nothing active ${hhmm(g.start)}-${hhmm(g.end)}`);
          r.setAttribute("data-q", g.question);
          r.addEventListener("click", (ev) => { if (!dragged) pickOr(ev, "q", g.question, () => showQuestion(g.question)); });
          r.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              pickOr(ev, "q", g.question, () => showQuestion(g.question));
            }
          });
        } else {
          r.setAttribute("aria-hidden", "true");
        }
        r.append(el("svg:title", {}, `nothing active ${hhmm(g.start)}-${hhmm(g.end)}`));
        svg.append(r);
      }
    }
    // time you dropped from this lane: where it was, a dashed outline
    for (const a of view.answers.filter((a) => a.kind === "dropped" && (a.lane || "you") === lane && inRange(a))) {
      const ghost = el("svg:rect", { x: x(a.start) + 0.75, y: y + 2.75, width: Math.max(x(a.end) - x(a.start) - 1.5, 1), height: rowH - 5.5,
                                     rx: 3, class: "dropped", "pointer-events": "none", "aria-hidden": "true" });
      ghost.append(el("svg:title", {}, `dropped by you ${hhmm(a.start)}-${hhmm(a.end)}`));
      svg.append(ghost);
    }
    for (const e of view.entries.filter((e) => e.lane === lane && inRange(e))) {
      const r = el("svg:rect", { x: x(e.start), y: y + 2, width: Math.max(x(e.end) - x(e.start), 2), height: rowH - 4, rx: 3,
                                 class: "bar" + (faded(e.kind) ? " faded" : ""), role: "button", tabindex: 0,
                                 style: `fill: var(${COLORS[e.kind]})`, "data-n": e.n,
                                 "aria-label": `${e.task}, ${laneName(e.lane)}, ${hhmm(e.start)}-${hhmm(e.end)}, ${e.minutes} min, ${e.sources || sourceLabel(e)}` });
      const marks = [];
      if (e.source === "manual") {
        marks.push(el("svg:rect", { x: x(e.start), y: y + 2, width: Math.max(x(e.end) - x(e.start), 2), height: rowH - 4, rx: 3,
                                    fill: "url(#added-hatch)", class: "added" + (faded(e.kind) ? " faded" : ""), "pointer-events": "none" }));
      } else if (e.given && x(e.end) - x(e.start) >= 8) {
        marks.push(el("svg:circle", { cx: x(e.start) + 5, cy: y + 7, r: 2.5, class: "given" + (faded(e.kind) ? " faded" : ""),
                                      "pointer-events": "none" }));
      }
      r.addEventListener("pointerenter", (ev) => showChartTooltip(e, ev, r));
      r.addEventListener("pointermove", (ev) => positionChartTooltip(ev.clientX, ev.clientY));
      r.addEventListener("pointerleave", hideChartTooltip);
      r.addEventListener("focus", () => showChartTooltip(e, null, r));
      r.addEventListener("blur", hideChartTooltip);
      r.addEventListener("click", (ev) => { hideChartTooltip(); if (!dragged) pickEntry(ev, e.n); });
      r.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          hideChartTooltip();
          pickEntry(ev, e.n);
        }
      });
      svg.append(r, ...marks);
    }
  });
  const pointX = (ev) => ev.clientX - svg.getBoundingClientRect().left;
  svg.addEventListener("wheel", (ev) => {
    const px = pointX(ev);
    if (ev.deltaY === 0 || px < labelW) return;
    ev.preventDefault();
    const boundsStart = Date.parse(view.bounds.start), boundsEnd = Date.parse(view.bounds.end);
    const boundsWidth = boundsEnd - boundsStart;
    const minWidth = Math.min(MIN_ZOOM, boundsWidth);
    const currentRange = range();
    const width = Math.min(boundsWidth, Math.max(minWidth,
      (currentRange.end - currentRange.start) * (ev.deltaY < 0 ? 0.8 : 1.25)));
    if (width >= boundsWidth) return setZoom(null);
    const anchor = timeAt(px);
    const fraction = (anchor - currentRange.start) / (currentRange.end - currentRange.start);
    const start = Math.max(boundsStart, Math.min(anchor - width * fraction, boundsEnd - width));
    setZoom({ start, end: start + width });
  }, { passive: false });
  svg.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 || pointX(ev) < labelW) return;
    from = pointX(ev);
    dragged = false;
  });
  svg.addEventListener("pointermove", (ev) => {
    if (from === null) return;
    const px = Math.min(Math.max(pointX(ev), labelW), labelW + inner);
    if (!dragged && Math.abs(px - from) < 6) return;
    if (!dragged) {
      dragged = true;
      svg.setPointerCapture(ev.pointerId);
      brush = el("svg:rect", { y: 0, height, class: "brush", "pointer-events": "none" });
      svg.append(brush);
    }
    brush.setAttribute("x", Math.min(from, px));
    brush.setAttribute("width", Math.abs(px - from));
  });
  svg.addEventListener("pointerup", (ev) => {
    if (from === null) return;
    const a = timeAt(Math.min(from, pointX(ev))), b = timeAt(Math.max(from, pointX(ev)));
    from = null;
    if (!dragged) return;
    const mid = (a + b) / 2;
    setZoom(b - a >= MIN_ZOOM ? { start: a, end: b } : { start: mid - MIN_ZOOM / 2, end: mid + MIN_ZOOM / 2 });
  });
  svg.addEventListener("dblclick", () => setZoom(null));
  box.append(svg);
  // a lane's name cut to what its column holds, once drawn: the bars start right after it
  for (const label of svg.querySelectorAll(".lane-label")) {
    const text = label.firstChild, full = text.data, room = labelW - 6 - Number(label.getAttribute("x"));
    for (let n = full.length; n > 1 && label.getComputedTextLength() > room; n--) text.data = full.slice(0, n - 1) + "…";
  }
  mark();
}
