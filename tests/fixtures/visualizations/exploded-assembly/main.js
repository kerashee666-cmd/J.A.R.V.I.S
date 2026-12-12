/*
 * A two stage parallel shaft gearbox.
 *
 * The teeth are real. Every gear is extruded from a tooth profile, the
 * pitch circles are tangent, and the shafts turn at the ratios the tooth
 * counts give: the intermediate shaft at half the input speed and the
 * output at a quarter of it. Nothing here is a speed typed in by hand.
 *
 * Pull the assembly apart and every shaft slides out of the casing along
 * its own axis, with its gears fanned off it.
 */
import { Workbench, THREE } from '/vendor/jarvis-workbench.js';
import {
  material, bevelBox, ring, disc, shaft as shaftGeo, gear, rivetField
} from '/vendor/jarvis-three-kit.js';

const canvas = document.getElementById('stage');
const bench = new Workbench(canvas, {
  name: 'gearbox',
  quality: 'auto',
  background: 0x01060a,
  fov: 36
});
bench.bind(window.jarvis);

const A = bench.assembly;

const steel = material('steel');
const aluminium = material('aluminium');
const bronze = material('brass');
const ghost = material('steel', {
  transparent: true, opacity: 0.10, depthWrite: false,
  roughness: 0.22, metalness: 0.45, color: 0x7f95a6
});

/* -- the gearing ------------------------------------------------------- */

/* A spur gear with a real tooth profile. The pitch radius and the tooth
   count fix the module; the module fixes the tip circle and the root
   circle, so two gears of the same module mesh at the sum of their
   pitch radii and their teeth clear each other by a quarter of a
   module. */
function spurGear(teeth, pitchRadius, width, bore, gapFirst) {
  const module = 2 * pitchRadius / teeth;
  const outer = pitchRadius + module;
  const depth = 2.25 * module;
  const step = Math.PI * 2 / teeth;
  /* The kit builds a gear with its axis up. Lay it down so the axis runs
     along Z, and phase it: a tooth points along +X, or a gap does, so
     that two gears meet tooth to gap. */
  const phase = gapFirst ? (Math.PI - 0.96 * step) : (-0.46 * step);
  const mesh = new THREE.Mesh(gear(teeth, outer, width, bore, depth), steel);
  mesh.rotation.set(Math.PI / 2, phase, 0);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  mesh.userData.phase = phase;
  mesh.userData.teeth = teeth;
  return mesh;
}

const N_A = 18, N_B = 36, N_C = 16, N_D = 32;
const RP_A = 0.30, RP_B = 0.60, RP_C = 0.26, RP_D = 0.52;
const X_A = 0;
const X_B = RP_A + RP_B;
const X_C = X_B;
const X_D = X_B + RP_C + RP_D;
const Z_STAGE1 = 0.78;
const Z_STAGE2 = -0.34;

/* -- the shafts -------------------------------------------------------- */

function makeShaft(x, radius, length) {
  const group = new THREE.Group();
  group.position.set(x, 0, 0);
  const body = new THREE.Mesh(shaftGeo(radius, length), steel);
  body.rotation.x = Math.PI / 2;
  body.castShadow = true;
  body.receiveShadow = true;
  group.add(body);
  /* A keyway flat, so the shaft reads as a shaft and not a tube. */
  const key = new THREE.Mesh(bevelBox(radius * 0.4, radius * 0.3, 0.5, 0.01),
                             aluminium);
  key.position.set(0, radius * 0.92, 0.6);
  key.castShadow = true;
  group.add(key);
  return group;
}

const inputShaft = makeShaft(X_A, 0.09, 3.0);
const coupling = new THREE.Mesh(disc(0.22, 0.09), aluminium);
coupling.rotation.x = Math.PI / 2;
coupling.position.z = 1.45;
coupling.castShadow = true;
inputShaft.add(coupling);
A.add('input-shaft', inputShaft, { name: 'Input shaft', kind: 'shaft',
                                   explode: [0, 0, 1.7] });

const midShaft = makeShaft(X_B, 0.10, 3.0);
A.add('intermediate-shaft', midShaft, { name: 'Intermediate shaft',
                                        kind: 'shaft',
                                        explode: [0, 2.1, 0] });

const outputShaft = makeShaft(X_D, 0.11, 3.0);
const outFlange = new THREE.Mesh(disc(0.26, 0.1), aluminium);
outFlange.rotation.x = Math.PI / 2;
outFlange.position.z = -1.45;
outFlange.castShadow = true;
outputShaft.add(outFlange);
A.add('output-shaft', outputShaft, { name: 'Output shaft', kind: 'shaft',
                                      explode: [0, 0, -1.7] });

/* -- the gears, each one hung off its own shaft ------------------------ */

const gearA = spurGear(N_A, RP_A, 0.20, 0.09, false);
gearA.position.set(0, 0, Z_STAGE1);
A.add('pinion-input', gearA, { name: 'Input pinion', kind: 'gear',
                                parent: 'input-shaft',
                                explode: [0, -0.85, 0] });

const gearB = spurGear(N_B, RP_B, 0.17, 0.10, true);
gearB.position.set(0, 0, Z_STAGE1);
A.add('gear-large', gearB, { name: 'First gear', kind: 'gear',
                             parent: 'intermediate-shaft',
                             explode: [0, 0.85, 0] });

const gearC = spurGear(N_C, RP_C, 0.20, 0.10, false);
gearC.position.set(0, 0, Z_STAGE2);
A.add('pinion-output', gearC, { name: 'Second pinion', kind: 'gear',
                                parent: 'intermediate-shaft',
                                explode: [0, -0.85, 0] });

const gearD = spurGear(N_D, RP_D, 0.17, 0.11, true);
gearD.position.set(0, 0, Z_STAGE2);
A.add('gear-output', gearD, { name: 'Output gear', kind: 'gear',
                              parent: 'output-shaft',
                              explode: [0, 0.85, 0] });

/* -- the casing -------------------------------------------------------- */

const housing = new THREE.Group();
const shell = new THREE.Mesh(bevelBox(3.05, 1.9, 2.95, 0.09), ghost);
shell.position.set(0.85, 0, 0.05);
housing.add(shell);

/* End frames, in solid metal, so the casing has a bolted structure. */
[1.53, -1.43].forEach(function (z) {
  const top = new THREE.Mesh(bevelBox(3.05, 0.24, 0.12, 0.03), aluminium);
  top.position.set(0.85, 0.92, z);
  top.castShadow = true; top.receiveShadow = true;
  housing.add(top);
  const bottom = new THREE.Mesh(bevelBox(3.05, 0.24, 0.12, 0.03), aluminium);
  bottom.position.set(0.85, -0.92, z);
  bottom.castShadow = true; bottom.receiveShadow = true;
  housing.add(bottom);
  const left = new THREE.Mesh(bevelBox(0.24, 1.6, 0.12, 0.03), aluminium);
  left.position.set(-0.60, 0, z);
  left.castShadow = true; left.receiveShadow = true;
  housing.add(left);
  const right = new THREE.Mesh(bevelBox(0.24, 1.6, 0.12, 0.03), aluminium);
  right.position.set(2.30, 0, z);
  right.castShadow = true; right.receiveShadow = true;
  housing.add(right);
});

/* A sump below the casing, and a sight glass on the end frame. */
const sump = new THREE.Mesh(bevelBox(3.05, 0.5, 2.95, 0.06), ghost);
sump.position.set(0.85, -1.15, 0.05);
housing.add(sump);
const sight = new THREE.Mesh(bevelBox(0.12, 0.34, 0.12, 0.02), bronze);
sight.position.set(-0.48, -0.55, 1.45);
sight.castShadow = true;
housing.add(sight);

A.add('housing', housing, { name: 'Casing', kind: 'housing',
                           explode: [0, 0, 0] });

/* -- bearings, pressed into the casing --------------------------------- */

const bearings = new THREE.Group();
[X_A, X_B, X_D].forEach(function (x) {
  [-1.08, 1.12].forEach(function (z) {
    const outerRace = new THREE.Mesh(ring(0.115, 0.20, 0.15), steel);
    outerRace.rotation.x = Math.PI / 2;
    outerRace.position.set(x, 0, z);
    outerRace.castShadow = true; outerRace.receiveShadow = true;
    bearings.add(outerRace);
    const innerRace = new THREE.Mesh(ring(0.095, 0.115, 0.16), bronze);
    innerRace.rotation.x = Math.PI / 2;
    innerRace.position.set(x, 0, z);
    innerRace.castShadow = true;
    bearings.add(innerRace);
  });
});
A.add('bearings', bearings, { name: 'Bearing races', kind: 'bearing',
                              parent: 'housing',
                              explode: [0, 0, 0] });

/* -- the fasteners ----------------------------------------------------- */

const frontBolts = rivetField({ cols: 9, rows: 5, width: 2.7, height: 1.5,
                                radius: 0.03, z: 1.61,
                                material: steel });
frontBolts.position.set(0.85, 0, 0);
A.add('fasteners-front', frontBolts, { name: 'Front fasteners',
                                        kind: 'fastener',
                                        parent: 'housing',
                                        explode: [0, 0, 1.7] });

const rearBolts = rivetField({ cols: 9, rows: 5, width: 2.7, height: 1.5,
                               radius: 0.03, z: -1.51,
                               material: steel });
rearBolts.position.set(0.85, 0, 0);
A.add('fasteners-rear', rearBolts, { name: 'Rear fasteners',
                                       kind: 'fastener',
                                       parent: 'housing',
                                       explode: [0, 0, -1.7] });

/* -- the mechanism ----------------------------------------------------- */

const params = { rpm: 120 };
bench.params.rpm = params.rpm;

let spin = 0;

function update(dt) {
  const omega = (params.rpm * Math.PI * 2) / 60;
  spin = (spin + omega * dt) % (Math.PI * 2);

  /* Each gear turns at the ratio its tooth count gives, and the
     direction alternates because two wheels that mesh turn opposite
     ways. */
  const s1 = spin;
  const s2 = -spin * (N_A / N_B);
  const s3 = -s2 * (N_C / N_D);
  gearA.rotation.y = gearA.userData.phase + s1;
  gearB.rotation.y = gearB.userData.phase + s2;
  gearC.rotation.y = gearC.userData.phase + s2;
  gearD.rotation.y = gearD.userData.phase + s3;

  const ratio = (N_A / N_B) * (N_C / N_D);
  bench.telemetry = [
    { name: 'Input speed', value: Math.round(params.rpm), unit: 'rpm',
      kind: 'illustrative' },
    { name: 'Output speed', value: Math.round(params.rpm * ratio),
      unit: 'rpm', kind: 'derived' },
    { name: 'Reduction', value: Math.round((1 / ratio) * 100) / 100,
      unit: ':1', kind: 'derived' },
    { name: 'Mesh frequency', value: Math.round(params.rpm * N_A / 60),
      unit: 'Hz', kind: 'derived' }
  ];
  bench.status = Math.round(params.rpm) + ' rpm in, '
    + Math.round(params.rpm * ratio) + ' rpm out, ' + (1 / ratio).toFixed(1)
    + ':1 reduction';
}

window.jarvis.on('setParam', function (a) {
  if (a.name === 'rpm') { params.rpm = Math.max(0, Math.min(600, a.value)); }
});
window.jarvis.on('setParams', function (a) {
  const values = a.values || {};
  if (values.rpm !== undefined) {
    params.rpm = Math.max(0, Math.min(600, values.rpm));
  }
});

bench.stage.onFrame(update);
bench.onState = function (state) { window.jarvis.set(state); };

bench.labels.add('input-shaft', 'Input shaft');
bench.labels.add('gear-large', 'First gear');
bench.labels.add('gear-output', 'Output gear');

bench.frame({ distance: 0.95 });
bench.start();
window.jarvis.ready();
