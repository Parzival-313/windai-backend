// Generates tests/fixtures/layout_js.json from the frontend's own JavaScript.
//
// It cuts `Geo` and `generateLayout` (plus `MODELS` for rotor diameters) out of
// tests/fixtures/AeolusAi.reference.html, runs them in Node on a set of sites, and records each input and
// the resulting turbines + layoutInfo. tests/test_layout.py runs app/physics/layout.py on
// the same inputs and compares (design §6: "Python output must equal the JS output").
// The SHA-256 of the cut-out source is stored, so a test fails if the frontend's layout
// code changes and this fixture is stale.
//
// Run from the repo root on the host (Node 18+), only when the frontend's layout code changes:
//   node tests/fixtures/make_layout_fixture.mjs
// Optional: `--sweep <file>` also writes a large every-degree direction sweep to <file>
// (for a one-off robustness check; it is not committed).
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";

const html = readFileSync("tests/fixtures/AeolusAi.reference.html", "utf8").replace(/\r\n/g, "\n");
function cut(start, end) {
  const i = html.indexOf(start);
  const j = html.indexOf(end, i);
  if (i < 0 || j < 0) throw new Error(`block '${start}' not found in tests/fixtures/AeolusAi.reference.html`);
  return html.slice(i, j);
}
const geoSrc = cut("const Geo = {", "const Merc = {");
const layoutSrc = cut("function generateLayout(", "function layoutStats(");
const modelsSrc = cut("const MODELS = {", "function rotorRPM(");

const { Geo, generateLayout, MODELS } = new Function(
  `const DEG = Math.PI / 180;\n${modelsSrc}\n${geoSrc}\n${layoutSrc}\nreturn { Geo, generateLayout, MODELS };`,
)();

const DEG_JS = Math.PI / 180; // same expression as the frontend's DEG
const site = (o) => ({ turbines: [], layoutInfo: null, ...o });
const snapshot = (s) => s.turbines.map((t) => ({ id: t.id, lat: t.lat, lon: t.lon, manual: !!t.manual, outside: !!t.outside }));
const params = (s) => ({ lat: s.lat, lon: s.lon, radius: s.radius, count: s.count, model: s.model, D: MODELS[s.model].D, layoutDir: s.layoutDir });

function record(name, s, keepManual) {
  const before = snapshot(s);
  generateLayout(s, keepManual);
  return { name, input: { ...params(s), keepManual, turbines: before }, output: { turbines: snapshot(s), layoutInfo: s.layoutInfo } };
}

// Move turbine `id` by (east, north) metres and mark it manual, like a drag in the browser.
function drag(s, id, east, north) {
  const f = Geo.frame(s.lat, s.lon);
  const t = s.turbines.find((x) => x.id === id);
  const p = f.toLocal(t.lat, t.lon);
  const g = f.toGeo(p.x + east, p.z - north);
  t.lat = g.lat; t.lon = g.lon; t.manual = true;
}

const cases = [];
const fresh = [
  ["coxs-bazar-seed", { lat: 21.4347, lon: 92.0053, radius: 3000, count: 16, model: "g62", layoutDir: 200 }],
  ["new-site-defaults", { lat: 21.5, lon: 91.9, radius: 1800, count: 12, model: "g45", layoutDir: 270 }],
  ["map-pick-defaults", { lat: 22.1, lon: 91.2, radius: 1500, count: 10, model: "g45", layoutDir: 270 }],
  ["kutubdia", { lat: 21.815, lon: 91.86, radius: 1600, count: 10, model: "g62", layoutDir: 200 }],
  ["rangpur", { lat: 25.75, lon: 89.25, radius: 2000, count: 12, model: "g45", layoutDir: 200 }],
  ["kuakata", { lat: 21.83, lon: 90.14, radius: 1800, count: 12, model: "g45", layoutDir: 200 }],
  ["one-turbine", { lat: 21.0, lon: 91.0, radius: 500, count: 1, model: "g36", layoutDir: 0 }],
  ["too-small-relaxed", { lat: 21.0, lon: 91.0, radius: 500, count: 80, model: "g62", layoutDir: 90 }],
  ["max-radius-max-count", { lat: 20.0, lon: 92.5, radius: 6000, count: 80, model: "g36", layoutDir: 45 }],
  ["tight-fit", { lat: 22.5, lon: 90.5, radius: 1200, count: 20, model: "g45", layoutDir: 315 }],
  ["north-europe", { lat: 60.0, lon: 10.0, radius: 2500, count: 15, model: "g45", layoutDir: 225 }],
  ["southern-hemisphere", { lat: -33.9, lon: 151.2, radius: 2200, count: 14, model: "g62", layoutDir: 135 }],
  ["near-dateline", { lat: 10.0, lon: 179.98, radius: 3000, count: 12, model: "g36", layoutDir: 359 }],
];
for (const [name, o] of fresh) cases.push(record(name, site(o), false));
for (const dir of [0, 37, 90, 123, 180, 211, 270, 333]) {
  cases.push(record(`direction-${dir}`, site({ lat: 21.7, lon: 91.6, radius: 2300, count: 18, model: "g45", layoutDir: dir }), false));
}

// keepManual flows: build a layout, drag turbines, then change one parameter and regenerate.
function dragged() {
  const s = site({ lat: 21.4347, lon: 92.0053, radius: 3000, count: 16, model: "g62", layoutDir: 200 });
  generateLayout(s, false);
  drag(s, "T03", 220, -140); // stays inside
  drag(s, "T07", 0, 3200); // pushed outside the circle
  drag(s, "T12", -60, 75);
  return s;
}
cases.push(record("keep-manual-same-params", dragged(), true));
cases.push(record("keep-manual-radius-change", Object.assign(dragged(), { radius: 2400 }), true));
cases.push(record("keep-manual-count-up", Object.assign(dragged(), { count: 24 }), true));
cases.push(record("keep-manual-count-below-manual", Object.assign(dragged(), { count: 2 }), true));
cases.push(record("keep-manual-direction-change", Object.assign(dragged(), { layoutDir: 45 }), true));
cases.push(record("keep-manual-model-change", Object.assign(dragged(), { model: "g36" }), true));
cases.push(record("regenerate-drops-manual", dragged(), false));

const fixture = {
  generatedBy: "tests/fixtures/make_layout_fixture.mjs",
  source: "tests/fixtures/AeolusAi.reference.html",
  sourceSha256: createHash("sha256").update(geoSrc + layoutSrc, "utf8").digest("hex"),
  note: "layoutInfo.relaxed is always true in the frontend (it compares a new array by reference); the backend reports the intended meaning instead, see tests/test_layout.py",
  cases,
};
writeFileSync("tests/fixtures/layout_js.json", JSON.stringify(fixture) + "\n");
console.log(`wrote tests/fixtures/layout_js.json (${cases.length} cases)`);

// V8's Math.sin / Math.cos for every whole degree (layoutDir is always a whole degree).
// They differ from Python's libm in the last bit for some angles, which can change which of
// two exactly-equidistant grid points the layout picks. JS prints the shortest decimal that
// round-trips, and Python parses it back to the same double, so the table is exact.
const trig = [];
for (let d = 0; d < 360; d++) trig.push(`    (${Math.sin(d * DEG_JS)}, ${Math.cos(d * DEG_JS)}),  # ${d}°`);
writeFileSync(
  "app/physics/js_trig.py",
  `"""V8's \`Math.sin(d·π/180)\` and \`Math.cos(d·π/180)\` for d = 0…359 (whole degrees).

GENERATED by tests/fixtures/make_layout_fixture.mjs (Node ${process.version}). Do not edit.
Used by app/physics/layout.py so the backend's layout equals the browser's bit for bit.
"""

SIN_COS_BY_DEGREE: tuple[tuple[float, float], ...] = (
${trig.join("\n")}
)
`,
);
console.log("wrote app/physics/js_trig.py (360 degrees)");

const sweepAt = process.argv.indexOf("--sweep");
if (sweepAt > 0) {
  const sweep = [];
  for (let dir = 0; dir < 360; dir++) {
    sweep.push(record(`sweep-a-${dir}`, site({ lat: 22.0, lon: 91.0, radius: 2000, count: 12, model: "g45", layoutDir: dir }), false));
    sweep.push(record(`sweep-b-${dir}`, site({ lat: 21.4, lon: 92.0, radius: 1300, count: 25, model: "g62", layoutDir: dir }), false));
    sweep.push(record(`sweep-c-${dir}`, site({ lat: 23.0, lon: 89.5, radius: 4100, count: 40, model: "g36", layoutDir: dir }), false));
  }
  writeFileSync(process.argv[sweepAt + 1], JSON.stringify({ cases: sweep }) + "\n");
  console.log(`wrote sweep (${sweep.length} cases) to ${process.argv[sweepAt + 1]}`);
}
