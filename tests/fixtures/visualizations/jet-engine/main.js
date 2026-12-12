/*
 * A turbofan engine, built from the workbench kit.
 *
 * The parts are real: an inlet lip, a fan, three compressor stages, an
 * annular combustor with fuel nozzles, two turbine stages, a shaft, and a
 * casing that can be hidden or cut away to see the inside.
 *
 * The rotor speed is a modelled value driven by a throttle, not a
 * measurement, and the telemetry says so.
 */
import { Workbench, THREE } from '/vendor/jarvis-workbench.js';
import {
  material, chamferedCylinder, bladeStage, combustorCan, ring, flange,
  finnedCylinder, disc, shaft as shaftGeo, boltCircle, pipe
} from '/vendor/jarvis-three-kit.js';

const canvas = document.getElementById('stage');
const bench = new Workbench(canvas, {
  name: 'turbofan',
  quality: 'auto',
  background: 0x01060a,
  fov: 40
});
bench.bind(window.jarvis);

const A = bench.assembly;
const steel = material('steel');
const titanium = material('titanium');
const aluminium = material('aluminium');
const composite = material('composite');
const hot = material('hot');

/* The engine is built along Y and then laid on its side, so the camera
   sees it the way an engine is usually drawn. */
const AXIS = 0;

function at(y) { return new THREE.Vector3(0, y, 0); }

/* --- inlet and fan ------------------------------------------------- */

const inlet = new THREE.Group();
const lip = new THREE.Mesh(
  new THREE.LatheGeometry([
    new THREE.Vector2(1.02, 0.02), new THREE.Vector2(1.14, 0.10),
    new THREE.Vector2(1.18, 0.30), new THREE.Vector2(1.10, 0.52),
    new THREE.Vector2(1.00, 0.52), new THREE.Vector2(0.98, 0.30),
    new THREE.Vector2(0.94, 0.10), new THREE.Vector2(1.02, 0.02)
  ], 56), aluminium);
lip.castShadow = true; lip.receiveShadow = true;
inlet.add(lip);
const spinner = new THREE.Mesh(
  new THREE.LatheGeometry([
    new THREE.Vector2(0.0, -0.28), new THREE.Vector2(0.14, -0.16),
    new THREE.Vector2(0.22, 0.02), new THREE.Vector2(0.22, 0.14)
  ], 28), aluminium);
spinner.castShadow = true;
inlet.add(spinner);
const inletRing = new THREE.Mesh(ring(0.98, 1.2, 0.1), steel);
inletRing.position.y = 0.06;
inlet.add(inletRing);
A.add('intake', inlet, { name: 'Inlet', kind: 'duct', explode: [0, -0.9, 0] });

const fan = bladeStage({
  count: 22, discRadius: 0.95, discThickness: 0.1, hubRadius: 0.42,
  span: 0.52, chord: 0.34, twist: 0.62, material: aluminium,
  bladeMaterial: aluminium, shroud: false
});
fan.position.y = 0.62;
A.add('fan', fan, { name: 'Fan', kind: 'rotor', explode: [0, -0.45, 0] });

/* --- compressor ---------------------------------------------------- */

const compressor = new THREE.Group();
const stageCount = 3;
for (let i = 0; i < stageCount; i++) {
  const radius = 0.86 - i * 0.14;
  const stage = bladeStage({
    count: 30 - i * 2,
    discRadius: radius, discThickness: 0.07,
    hubRadius: radius * 0.55, span: radius * 0.5,
    chord: 0.2 - i * 0.02, twist: 0.5, material: titanium
  });
  stage.position.y = 1.15 + i * 0.55;
  compressor.add(stage);
}
const compressorDrum = new THREE.Mesh(
  chamferedCylinder({ radius: 0.42, height: 1.5, chamfer: 0.03 }),
  titanium);
compressorDrum.position.y = 1.7;
compressorDrum.castShadow = true;
compressor.add(compressorDrum);
A.add('compressor', compressor, {
  name: 'Compressor', kind: 'rotor', explode: [0, 0.25, 0]
});

/* --- combustor ----------------------------------------------------- */

const combustor = combustorCan({
  outerRadius: 0.62, innerRadius: 0.42, length: 0.85, nozzleCount: 16
});
combustor.position.y = 3.2;
A.add('combustor', combustor, {
  name: 'Combustion chamber', kind: 'combustor', explode: [0, 0.85, 0]
});

/* --- turbine ------------------------------------------------------- */

const turbine = new THREE.Group();
for (let i = 0; i < 2; i++) {
  const stage = bladeStage({
    count: 26 - i * 4,
    discRadius: 0.66 + i * 0.08, discThickness: 0.09,
    hubRadius: 0.3, span: 0.3, chord: 0.24, twist: -0.45,
    material: hot
  });
  stage.position.y = 4.15 + i * 0.5;
  turbine.add(stage);
}
A.add('turbine', turbine, {
  name: 'Turbine', kind: 'rotor', explode: [0, 1.35, 0]
});

/* --- exhaust -------------------------------------------------------- */

const exhaust = new THREE.Group();
const nozzle = new THREE.Mesh(
  new THREE.LatheGeometry([
    new THREE.Vector2(0.30, 0.0), new THREE.Vector2(0.52, 0.55),
    new THREE.Vector2(0.62, 0.95), new THREE.Vector2(0.60, 1.0),
    new THREE.Vector2(0.46, 0.6), new THREE.Vector2(0.26, 0.02)
  ], 48), titanium);
nozzle.castShadow = true; nozzle.receiveShadow = true;
exhaust.add(nozzle);
const plug = new THREE.Mesh(
  new THREE.LatheGeometry([
    new THREE.Vector2(0.0, 0.02), new THREE.Vector2(0.22, 0.18),
    new THREE.Vector2(0.26, 0.5), new THREE.Vector2(0.0, 0.52)
  ], 32), composite);
exhaust.add(plug);
exhaust.position.y = 5.1;
A.add('exhaust', exhaust, { name: 'Exhaust', kind: 'duct', explode: [0, 1.9, 0] });

/* --- shaft and casing ---------------------------------------------- */

const core = new THREE.Group();
const coreShaft = new THREE.Mesh(shaftGeo(0.1, 5.4), steel);
coreShaft.position.y = 2.7;
coreShaft.castShadow = true;
core.add(coreShaft);
A.add('shaft', core, { name: 'Shaft', kind: 'rotor', explode: [0, 0, 0] });

const casing = new THREE.Group();
const casingBody = new THREE.Mesh(
  new THREE.LatheGeometry([
    new THREE.Vector2(1.2, 0.0), new THREE.Vector2(1.32, 0.5),
    new THREE.Vector2(1.24, 1.6), new THREE.Vector2(0.95, 2.5),
    new THREE.Vector2(0.88, 3.4), new THREE.Vector2(0.95, 4.1),
    new THREE.Vector2(0.82, 4.8)
  ], 48), composite);
casingBody.castShadow = true; casingBody.receiveShadow = true;
casing.add(casingBody);
const bandSpec = [[1.30, 0.5], [1.22, 1.6], [0.93, 2.5], [0.86, 3.4]];
bandSpec.forEach(function (spec) {
  const band = new THREE.Mesh(ring(spec[0], spec[0] + 0.035, 0.08), aluminium);
  band.position.y = spec[1];
  band.castShadow = true;
  casing.add(band);
});
A.add('casing', casing, { name: 'Casing', kind: 'shell', explode: [0, 0, 0] });

/* The casing is ghosted so the stages inside can be read. It is still a
   part: it can be hidden, isolated or made solid again. */
const casingMaterials = [];
casing.traverse(function (node) {
  if (node.material) { casingMaterials.push(node.material); }
});
casingMaterials.forEach(function (m) {
  m.transparent = true;
  m.opacity = 0.17;
  m.depthWrite = false;
});

/* --- fuel line ------------------------------------------------------ */

const fuel = new THREE.Mesh(
  pipe([[0.62, 2.75, 0], [0.95, 3.0, 0.3], [0.9, 3.2, 0.1],
        [0.6, 3.2, 0]], 0.035, 32, 10), steel);
fuel.castShadow = true;
A.add('fuel', fuel, { name: 'Fuel line', kind: 'pipe', explode: [0, 0.9, 0.5] });

/* --- labels --------------------------------------------------------- */

['intake', 'fan', 'compressor', 'combustor', 'turbine', 'exhaust']
  .forEach(function (id) { bench.labels.add(id); });
bench.labels.setVisible(false);

/* --- the simulation -------------------------------------------------- */

const params = { throttle: 0.72, rpm: 0 };
bench.params.throttle = params.throttle;

let n1 = 0;
function update(dt) {
  const target = params.throttle * 5200;
  n1 += (target - n1) * Math.min(1, dt * 0.6);
  params.rpm = n1;
  const rate = (n1 / 60) * Math.PI * 2;
  fan.rotation.y += rate * dt;
  const spool = n1 * 1.9;
  compressor.children.forEach(function (stage) {
    stage.rotation.y += (spool / 60) * Math.PI * 2 * dt;
  });
  turbine.children.forEach(function (stage) {
    stage.rotation.y -= (spool / 60) * Math.PI * 2 * dt * 1.25;
  });
  coreShaft.rotation.y += rate * dt;

  bench.telemetry = [
    { name: 'N1 (fan)', value: Math.round(n1), unit: 'rpm',
      kind: 'illustrative' },
    { name: 'N2 (core)', value: Math.round(n1 * 1.9), unit: 'rpm',
      kind: 'illustrative' },
    { name: 'Throttle', value: params.throttle, unit: 'frac',
      kind: 'measured' }
  ];
  bench.status = 'Fan ' + Math.round(n1) + ' rpm, throttle '
    + Math.round(params.throttle * 100) + '%';
}

/* The page's own parameter handling. The kit records the value; this
   applies it. Both handlers run. */
window.jarvis.on('setParam', function (a) {
  if (a.name === 'throttle') { params.throttle = a.value; }
});
window.jarvis.on('setParams', function (a) {
  const values = a.values || {};
  if (values.throttle !== undefined) { params.throttle = values.throttle; }
});

bench.stage.onFrame(update);
bench.onState = function (state) { window.jarvis.set(state); };

/* Lay the engine on its side and frame it. */
A.root.rotation.x = -Math.PI / 2;
A.root.position.set(0, 0, 0);
bench.frame({ distance: 1.1 });
bench.start();

window.jarvis.ready();
