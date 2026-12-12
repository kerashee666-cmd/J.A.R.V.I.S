/*
 * A driven mass on a spring, with a damper - and an oscillogram.
 *
 * The mass obeys the equation of motion, m x'' + c x' + k x = F cos(wt),
 * integrated at a fixed small step. The spring really compresses, the
 * damper rod really slides, and the trace on the scope is the motion the
 * integration produced.
 *
 * The interesting thing on screen is the resonance: sweep the driving
 * frequency and the steady-state amplitude follows the closed form
 * F / sqrt((k - m w^2)^2 + (c w)^2), which the panel prints next to the
 * amplitude the simulation has actually reached.
 */
import { Workbench, THREE } from '/vendor/jarvis-workbench.js';
import {
  material, bevelBox, chamferedCylinder
} from '/vendor/jarvis-three-kit.js';

const canvas = document.getElementById('stage');
const bench = new Workbench(canvas, {
  name: 'spring-mass',
  quality: 'auto',
  background: 0x01060a,
  fov: 40
});
bench.bind(window.jarvis);

const A = bench.assembly;

const steel = material('steel');
const aluminium = material('aluminium');
const rubber = material('rubber');
const ceramic = material('ceramic');

/* -- the rig -------------------------------------------------------------- */

const WALL_X = -1.25;
const MASS_X = 0.30;
const MASS_HALF = 0.18;
const DAMPER_END = -0.70;
const REST_SPRING = 1.37;

const ground = new THREE.Mesh(bevelBox(4.6, 0.12, 2.0, 0.02), rubber);
ground.position.set(0.3, -0.62, 0);
ground.receiveShadow = true;
A.add('ground', ground, { name: 'Bench', kind: 'ground', explode: [0, 0, 0] });

const wall = new THREE.Mesh(bevelBox(0.22, 1.5, 0.7, 0.03), aluminium);
wall.position.set(WALL_X - 0.11, 0.05, 0);
wall.castShadow = true; wall.receiveShadow = true;
A.add('wall', wall, { name: 'Anchor wall', kind: 'housing', explode: [0, 0, 0] });

/* A coil spring of a fixed build length. It is scaled along its axis as
   the mass moves, which is how a spring shortens. */
function helix(length, radius, turns, wire, mat) {
  const points = [];
  const steps = 96;
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const a = t * turns * Math.PI * 2;
    points.push(new THREE.Vector3(t * length,
                                  Math.cos(a) * radius,
                                  Math.sin(a) * radius));
  }
  const curve = new THREE.CatmullRomCurve3(points);
  const mesh = new THREE.Mesh(
    new THREE.TubeGeometry(curve, 120, wire, 7, false), mat);
  mesh.castShadow = true;
  return mesh;
}

const spring = helix(REST_SPRING, 0.15, 11, 0.022, steel);
spring.position.set(WALL_X, 0, 0);
A.add('spring', spring, { name: 'Spring', kind: 'spring', explode: [0, 0, 0] });

const damperBody = new THREE.Mesh(
  chamferedCylinder({ radius: 0.085, height: 0.55, chamfer: 0.012 }),
  aluminium);
damperBody.rotation.z = -Math.PI / 2;
damperBody.position.set(WALL_X + 0.275, 0, 0);
damperBody.castShadow = true; damperBody.receiveShadow = true;
A.add('damper', damperBody, { name: 'Damper', kind: 'damper', explode: [0, 0, 0] });

const damperRod = new THREE.Mesh(
  chamferedCylinder({ radius: 0.032, height: 1, chamfer: 0.006 }),
  ceramic);
damperRod.rotation.z = -Math.PI / 2;
damperRod.castShadow = true;
A.add('damper-rod', damperRod, { name: 'Damper rod', kind: 'rod',
                                 explode: [0, 0, 0] });

const mass = new THREE.Mesh(bevelBox(0.36, 0.36, 0.36, 0.02), steel);
mass.position.set(MASS_X, 0, 0);
mass.castShadow = true; mass.receiveShadow = true;
A.add('mass', mass, { name: 'Mass', kind: 'mass', explode: [0, 0, 0] });

/* The force on the mass, drawn to scale. */
const forceShaft = new THREE.Mesh(
  chamferedCylinder({ radius: 0.022, height: 1, chamfer: 0.004 }),
  aluminium);
forceShaft.rotation.z = -Math.PI / 2;
const forceHead = new THREE.Mesh(
  new THREE.ConeGeometry(0.055, 0.14, 14), aluminium);
forceHead.rotation.z = -Math.PI / 2;
const forceGroup = new THREE.Group();
forceGroup.add(forceShaft);
forceGroup.add(forceHead);
forceGroup.position.set(MASS_X, 0.3, 0);
A.add('force', forceGroup, { name: 'Resultant force', kind: 'force',
                             explode: [0, 0, 0] });

/* -- the oscillogram ------------------------------------------------------ */

const SCOPE_X0 = 0.98;
const SCOPE_Y0 = -0.12;
const SCOPE_W = 1.24;
const SCOPE_H = 0.78;
const SCOPE_Z = -0.2;
const SCOPE_N = 240;

const scopeBack = new THREE.Mesh(bevelBox(SCOPE_W + 0.1, SCOPE_H + 0.1, 0.04, 0.01),
                                  rubber);
scopeBack.position.set(SCOPE_X0 + SCOPE_W / 2, SCOPE_Y0 + SCOPE_H / 2, SCOPE_Z - 0.03);
scopeBack.receiveShadow = true;
A.add('scope', scopeBack, { name: 'Oscillogram', kind: 'instrument',
                            explode: [0, 0, 0] });

/* A grid and a centre line on the scope. */
const gridPoints = [];
for (let i = 1; i < 6; i++) {
  const gx = SCOPE_X0 + (SCOPE_W * i) / 6;
  gridPoints.push(new THREE.Vector3(gx, SCOPE_Y0, SCOPE_Z),
                   new THREE.Vector3(gx, SCOPE_Y0 + SCOPE_H, SCOPE_Z));
}
for (let i = 1; i < 4; i++) {
  const gy = SCOPE_Y0 + (SCOPE_H * i) / 4;
  gridPoints.push(new THREE.Vector3(SCOPE_X0, gy, SCOPE_Z),
                   new THREE.Vector3(SCOPE_X0 + SCOPE_W, gy, SCOPE_Z));
}
const scopeGrid = new THREE.LineSegments(
  new THREE.BufferGeometry().setFromPoints(gridPoints),
  new THREE.LineBasicMaterial({ color: 0x1d3b4a }));
scopeGrid.position.z = 0;
A.add('scope-grid', scopeGrid, { name: 'Scope grid', kind: 'instrument',
                                 explode: [0, 0, 0] });

const tracePositions = new Float32Array(SCOPE_N * 3);
const traceGeometry = new THREE.BufferGeometry();
traceGeometry.setAttribute('position',
                           new THREE.BufferAttribute(tracePositions, 3));
const trace = new THREE.Line(traceGeometry,
                             new THREE.LineBasicMaterial({ color: 0x3ae0ff }));
trace.frustumCulled = false;
trace.position.z = SCOPE_Z + 0.02;
A.add('trace', trace, { name: 'Displacement trace', kind: 'instrument',
                         explode: [0, 0, 0] });

/* Two lines at the amplitude the theory says the steady state should
   settle at, so the trace can be judged against it. */
function limitLine(sign, color) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(6), 3));
  const line = new THREE.Line(g, new THREE.LineBasicMaterial({ color: color }));
  line.frustumCulled = false;
  line.position.z = SCOPE_Z + 0.015;
  return line;
}
const limitTop = limitLine(1, 0xffc857);
const limitBottom = limitLine(-1, 0xffc857);
A.add('theory-top', limitTop, { name: 'Theory upper', kind: 'instrument',
                                 explode: [0, 0, 0] });
A.add('theory-bottom', limitBottom, { name: 'Theory lower', kind: 'instrument',
                                       explode: [0, 0, 0] });

/* -- the simulation ------------------------------------------------------- */

const params = { mass: 2.0, stiffness: 180, damping: 1.6, drive: 0.8, frequency: 1.5 };
Object.keys(params).forEach(function (k) { bench.params[k] = params[k]; });

const sim = { x: 0, v: 0, t: 0 };
const history = [];
let peak = 0;
let peakClock = 0;

function integrate(dt) {
  let left = Math.min(dt, 0.05);
  const h = 1 / 600;
  const m = params.mass;
  const k = params.stiffness;
  const c = params.damping;
  const f0 = params.drive;
  const w = 2 * Math.PI * params.frequency;
  while (left > 0) {
    const step = Math.min(h, left);
    left -= step;
    const drive = f0 * Math.cos(w * sim.t);
    const accel = (drive - c * sim.v - k * sim.x) / m;
    sim.v += accel * step;
    sim.x += sim.v * step;
    sim.t += step;
  }
}

function theoryAmplitude() {
  const m = params.mass;
  const k = params.stiffness;
  const c = params.damping;
  const w = 2 * Math.PI * params.frequency;
  const real = k - m * w * w;
  const imag = c * w;
  return params.drive / Math.sqrt(real * real + imag * imag);
}

function update(dt) {
  integrate(dt);

  const springLen = REST_SPRING + sim.x;
  spring.scale.x = springLen / REST_SPRING;

  const rodLen = 0.82 + sim.x;
  damperRod.scale.y = rodLen;
  damperRod.position.x = DAMPER_END + rodLen / 2;

  mass.position.x = MASS_X + sim.x;

  /* The resultant force on the mass, drawn at a fixed scale. */
  const k = params.stiffness;
  const c = params.damping;
  const w = 2 * Math.PI * params.frequency;
  const net = params.drive * Math.cos(w * sim.t) - c * sim.v - k * sim.x;
  const length = Math.max(0.12, Math.min(0.9, Math.abs(net) * 0.22));
  forceShaft.scale.y = length;
  forceShaft.position.x = net >= 0 ? length / 2 : -length / 2;
  forceHead.position.x = net >= 0 ? length : -length;
  forceHead.rotation.y = net >= 0 ? 0 : Math.PI;
  forceGroup.position.x = MASS_X + sim.x + MASS_HALF;

  /* The trace: the last six seconds of motion. */
  history.push(sim.x);
  while (history.length > SCOPE_N) { history.shift(); }
  const scale = Math.max(0.04, theoryAmplitude() * 1.35);
  for (let i = 0; i < SCOPE_N; i++) {
    const index = history.length - SCOPE_N + i;
    const value = index >= 0 ? history[index] : 0;
    tracePositions[i * 3] = SCOPE_X0 + (i / (SCOPE_N - 1)) * SCOPE_W;
    tracePositions[i * 3 + 1] = SCOPE_Y0 + SCOPE_H / 2
      + (value / scale) * (SCOPE_H / 2);
    tracePositions[i * 3 + 2] = 0;
  }
  traceGeometry.attributes.position.needsUpdate = true;

  /* The two lines the steady state should settle between. */
  const amp = theoryAmplitude();
  const top = limitTop.geometry.attributes.position;
  top.setXYZ(0, SCOPE_X0, SCOPE_Y0 + SCOPE_H / 2 + amp / scale * (SCOPE_H / 2), 0);
  top.setXYZ(1, SCOPE_X0 + SCOPE_W, SCOPE_Y0 + SCOPE_H / 2 + amp / scale * (SCOPE_H / 2), 0);
  top.needsUpdate = true;
  const bottom = limitBottom.geometry.attributes.position;
  bottom.setXYZ(0, SCOPE_X0, SCOPE_Y0 + SCOPE_H / 2 - amp / scale * (SCOPE_H / 2), 0);
  bottom.setXYZ(1, SCOPE_X0 + SCOPE_W, SCOPE_Y0 + SCOPE_H / 2 - amp / scale * (SCOPE_H / 2), 0);
  bottom.needsUpdate = true;

  /* The peak the run has actually reached, over the last four seconds. */
  peakClock += dt;
  if (peakClock > 4) { peakClock = 0; peak = 0; }
  peak = Math.max(peak, Math.abs(sim.x));

  const wn = Math.sqrt(params.stiffness / params.mass);
  const zeta = params.damping / (2 * Math.sqrt(params.stiffness * params.mass));

  bench.telemetry = [
    { name: 'Displacement', value: Math.round(sim.x * 1000), unit: 'mm',
      kind: 'derived' },
    { name: 'Velocity', value: Math.round(sim.v * 1000), unit: 'mm/s',
      kind: 'derived' },
    { name: 'Amplitude reached', value: Math.round(peak * 1000), unit: 'mm',
      kind: 'derived' },
    { name: 'Amplitude theory', value: Math.round(amp * 1000), unit: 'mm',
      kind: 'derived' },
    { name: 'Natural frequency', value: Math.round((wn / (2 * Math.PI)) * 100) / 100,
      unit: 'Hz', kind: 'derived' },
    { name: 'Damping ratio', value: Math.round(zeta * 1000) / 1000,
      unit: '', kind: 'derived' }
  ];
  bench.status = 'x = ' + (sim.x * 1000).toFixed(1) + ' mm, '
    + 'reached ' + (peak * 1000).toFixed(1) + ' mm, theory '
    + (amp * 1000).toFixed(1) + ' mm';
}

function setParam(name, value) {
  if (params[name] === undefined) { return; }
  const number = Number(value);
  if (!isFinite(number)) { return; }
  if (name === 'mass') { params.mass = Math.max(0.2, Math.min(8, number)); }
  else if (name === 'stiffness') {
    params.stiffness = Math.max(20, Math.min(600, number));
  } else if (name === 'damping') {
    params.damping = Math.max(0.05, Math.min(8, number));
  } else if (name === 'drive') {
    params.drive = Math.max(0, Math.min(5, number));
  } else if (name === 'frequency') {
    params.frequency = Math.max(0.1, Math.min(6, number));
  }
}

window.jarvis.on('setParam', function (a) { setParam(a.name, a.value); });
window.jarvis.on('setParams', function (a) {
  const values = a.values || {};
  Object.keys(values).forEach(function (key) { setParam(key, values[key]); });
});

bench.stage.onFrame(update);
bench.onState = function (state) { window.jarvis.set(state); };

bench.labels.add('mass', 'Mass');
bench.labels.add('spring', 'Spring');

bench.frame({ distance: 1.05 });
/* Look at the rig from the front, so the scope reads square on. */
bench.stage.camera.position.set(0.9, 0.75, 3.3);
bench.stage.controls.target.set(0.42, -0.02, 0);
bench.stage.controls.update();

bench.start();
window.jarvis.ready();
