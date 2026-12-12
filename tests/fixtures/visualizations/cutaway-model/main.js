/*
 * A cutaway axial piston pump.
 *
 * The casing is built as a half shell, with the near side taken away and
 * the cut faces left in brass, the way a section is drawn. The working
 * parts inside are on show: the rotating group with its nine bores, the
 * pistons running in them, the slipper pads, and the swash plate that
 * leans over them.
 *
 * The mechanism is the real one. Each piston stands out by the amount the
 * tilted plane gives it at its own angle, so the flow the pump makes is
 * worked out from that geometry rather than guessed at.
 */
import { Workbench, THREE } from '/vendor/jarvis-workbench.js';
import {
  material, bevelBox, ring, disc, chamferedCylinder, pipe
} from '/vendor/jarvis-three-kit.js';

const canvas = document.getElementById('stage');
const bench = new Workbench(canvas, {
  name: 'axial-piston-pump',
  quality: 'auto',
  background: 0x01060a,
  fov: 38
});
bench.bind(window.jarvis);

const A = bench.assembly;

const steel = material('steel');
const aluminium = material('aluminium');
const bronze = material('brass');
const ceramic = material('ceramic');
/* The casing is a shell with its near side cut away, so the inside
   faces have to be drawn as well as the outside. */
const casing = material('steel', {
  color: 0x76838d, roughness: 0.55, metalness: 0.75,
  side: THREE.DoubleSide
});

/* -- the numbers the machine is built from -------------------------------- */

const Z_PISTONS = 9;         /* pistons around the group */
const R_BORE = 0.52;         /* distance of a bore from the shaft axis */
const X_PLATE = 1.0;         /* where the swash plate sits along the axis */
const BORE_R = 0.16;         /* piston diameter */

/* -- helpers -------------------------------------------------------------- */

/* A cylinder lying along the X axis. */
function alongX(mesh, x) {
  mesh.rotation.z = -Math.PI / 2;
  mesh.position.x = x;
  return mesh;
}

/* Half a turned body: the near side is taken away, so the inside is on
   show. The cut runs along the Z zero plane. */
const CUT = Math.PI / 2;

function halfLathe(points, segments) {
  const pts = points.map(function (p) {
    return new THREE.Vector2(p[0], p[1]);
  });
  return new THREE.LatheGeometry(pts, segments || 40, CUT, Math.PI);
}

/* A coil spring, its axis along X. */
function helix(length, radius, turns, wire, mat) {
  const points = [];
  const steps = 72;
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const a = t * turns * Math.PI * 2;
    points.push(new THREE.Vector3(t * length,
                                  Math.cos(a) * radius,
                                  Math.sin(a) * radius));
  }
  const curve = new THREE.CatmullRomCurve3(points);
  const mesh = new THREE.Mesh(
    new THREE.TubeGeometry(curve, 64, wire, 6, false), mat);
  mesh.castShadow = true;
  return mesh;
}

/* -- the casing ----------------------------------------------------------- */

const housing = new THREE.Group();

const shell = alongX(new THREE.Mesh(halfLathe([
  [1.15, -1.7], [1.28, -1.7], [1.28, 1.7], [1.15, 1.7], [1.15, -1.7]
], 44), casing), 0.1);
shell.castShadow = true; shell.receiveShadow = true;
housing.add(shell);

const rearCap = alongX(new THREE.Mesh(halfLathe([
  [0.34, -0.06], [1.05, -0.06], [1.05, 0.06], [0.34, 0.06], [0.34, -0.06]
], 44), casing), -1.6);
rearCap.castShadow = true; rearCap.receiveShadow = true;
housing.add(rearCap);

const frontCover = alongX(new THREE.Mesh(halfLathe([
  [0.36, -0.06], [1.28, -0.06], [1.28, 0.06], [0.36, 0.06], [0.36, -0.06]
], 44), casing), 1.78);
frontCover.castShadow = true; frontCover.receiveShadow = true;
housing.add(frontCover);

/* The faces where the casing was cut, left in brass. */
const shellTop = new THREE.Mesh(bevelBox(3.4, 0.13, 0.05, 0.01), bronze);
shellTop.position.set(0.1, 1.215, 0);
housing.add(shellTop);
const shellBottom = new THREE.Mesh(bevelBox(3.4, 0.13, 0.05, 0.01), bronze);
shellBottom.position.set(0.1, -1.215, 0);
housing.add(shellBottom);
const capTop = new THREE.Mesh(bevelBox(0.05, 0.71, 0.12, 0.01), bronze);
capTop.position.set(-1.6, 0.695, 0);
housing.add(capTop);
const capBottom = new THREE.Mesh(bevelBox(0.05, 0.71, 0.12, 0.01), bronze);
capBottom.position.set(-1.6, -0.695, 0);
housing.add(capBottom);

/* The inlet and the outlet, elbowed out of the top of the casing. */
const inlet = new THREE.Mesh(
  pipe([[-0.95, 1.05, -0.2], [-0.95, 1.42, -0.2], [-0.95, 1.62, -0.45]],
       0.11, 28, 12), steel);
inlet.castShadow = true;
housing.add(inlet);
const outlet = new THREE.Mesh(
  pipe([[-0.35, 1.05, -0.6], [-0.35, 1.42, -0.6], [-0.35, 1.62, -0.85]],
       0.11, 28, 12), steel);
outlet.castShadow = true;
housing.add(outlet);
const portBossIn = new THREE.Mesh(bevelBox(0.3, 0.3, 0.3, 0.04), aluminium);
portBossIn.position.set(-0.95, 1.05, -0.2);
portBossIn.castShadow = true;
housing.add(portBossIn);
const portBossOut = new THREE.Mesh(bevelBox(0.3, 0.3, 0.3, 0.04), aluminium);
portBossOut.position.set(-0.35, 1.05, -0.6);
portBossOut.castShadow = true;
housing.add(portBossOut);

A.add('housing', housing, { name: 'Pump housing', kind: 'housing',
                           explode: [0, 0, 0] });

/* -- the rotating group --------------------------------------------------- */

const rotor = new THREE.Group();

const shaft = alongX(new THREE.Mesh(
  chamferedCylinder({ radius: 0.12, height: 3.5, chamfer: 0.012 }),
  steel), -0.1);
shaft.castShadow = true; shaft.receiveShadow = true;
rotor.add(shaft);

const backPlate = alongX(new THREE.Mesh(disc(0.64, 0.1), aluminium), -1.05);
backPlate.castShadow = true; backPlate.receiveShadow = true;
rotor.add(backPlate);

/* The valve plate turns with the group. */
const valvePlate = alongX(new THREE.Mesh(disc(0.66, 0.09), bronze), -1.14);
valvePlate.castShadow = true; valvePlate.receiveShadow = true;
rotor.add(valvePlate);
for (let i = 0; i < Z_PISTONS; i++) {
  const a = (i / Z_PISTONS) * Math.PI * 2;
  const port = alongX(new THREE.Mesh(ring(0.05, 0.1, 0.11), steel), -1.14);
  port.position.y = Math.cos(a) * R_BORE;
  port.position.z = Math.sin(a) * R_BORE;
  port.castShadow = true;
  rotor.add(port);
}

/* The bores the pistons run in. */
for (let i = 0; i < Z_PISTONS; i++) {
  const a = (i / Z_PISTONS) * Math.PI * 2;
  const tube = alongX(new THREE.Mesh(ring(0.11, 0.145, 1.55), aluminium),
                      -0.225);
  tube.position.y = Math.cos(a) * R_BORE;
  tube.position.z = Math.sin(a) * R_BORE;
  tube.castShadow = true; tube.receiveShadow = true;
  rotor.add(tube);
}

A.add('rotor', rotor, { name: 'Rotating group', kind: 'rotor',
                        explode: [-1.9, 0, 0] });

/* -- the swash plate and its bearing -------------------------------------- */

const swash = new THREE.Group();
const plate = new THREE.Mesh(disc(0.88, 0.1), steel);
/* The plate stands across the pump, its face square to the axis. */
plate.rotation.z = -Math.PI / 2;
plate.castShadow = true; plate.receiveShadow = true;
swash.add(plate);
/* The bearing bosses the slipper pads run against. */
for (let i = 0; i < Z_PISTONS; i++) {
  const a = (i / Z_PISTONS) * Math.PI * 2;
  const boss = new THREE.Mesh(new THREE.SphereGeometry(0.075, 14, 10), steel);
  boss.position.set(0, Math.cos(a) * R_BORE, Math.sin(a) * R_BORE);
  boss.castShadow = true;
  swash.add(boss);
}
const plateHub = alongX(new THREE.Mesh(
  chamferedCylinder({ radius: 0.2, height: 0.24, chamfer: 0.02 }),
  aluminium), 0.02);
plateHub.castShadow = true;
swash.add(plateHub);
swash.position.set(X_PLATE, 0, 0);
A.add('swash-plate', swash, { name: 'Swash plate', kind: 'plate',
                               explode: [1.6, 0, 0] });

/* The bearing and its shaft ride with the plate, because the plate is
   what they hold up. */
const camShaft = alongX(new THREE.Mesh(
  chamferedCylinder({ radius: 0.1, height: 0.95, chamfer: 0.01 }),
  steel), 0.35);
camShaft.castShadow = true;
A.add('cam-shaft', camShaft, { name: 'Cam shaft', kind: 'shaft',
                                parent: 'swash-plate',
                                explode: [2.0, 0, 0] });

const camBearing = alongX(new THREE.Mesh(ring(0.16, 0.3, 0.26), bronze),
                           0.45);
camBearing.castShadow = true; camBearing.receiveShadow = true;
A.add('cam-bearing', camBearing, { name: 'Cam bearing', kind: 'bearing',
                                    parent: 'swash-plate',
                                    explode: [2.4, 0, 0] });

/* -- the pistons ---------------------------------------------------------- */

const pistons = [];
for (let i = 0; i < Z_PISTONS; i++) {
  const a = (i / Z_PISTONS) * Math.PI * 2;
  const group = new THREE.Group();

  const body = alongX(new THREE.Mesh(
    chamferedCylinder({ radius: 0.08, height: 0.42, chamfer: 0.01 }),
    ceramic), -0.81);
  body.castShadow = true; body.receiveShadow = true;
  group.add(body);

  const rod = alongX(new THREE.Mesh(
    chamferedCylinder({ radius: 0.045, height: 0.53, chamfer: 0.008 }),
    steel), -0.335);
  rod.castShadow = true;
  group.add(rod);

  /* The slipper pad: a flat face that stays square to the swash plate. */
  const pad = new THREE.Mesh(
    chamferedCylinder({ radius: 0.075, height: 0.02, chamfer: 0.004 }),
    bronze);
  pad.castShadow = true;
  group.add(pad);

  const spring = helix(0.42, 0.095, 6, 0.012, steel);
  spring.position.x = -1.02;
  group.add(spring);

  group.position.set(X_PLATE - 0.4, Math.cos(a) * R_BORE,
                     Math.sin(a) * R_BORE);
  A.add('piston-' + (i + 1), group, {
    name: 'Piston ' + (i + 1), kind: 'piston',
    parent: 'rotor', explode: [0, 0, 0]
  });
  pistons.push({ group: group, pad: pad, angle: a, body: body, rod: rod });
}

/* -- the mechanism -------------------------------------------------------- */

const params = { swash: 9, rpm: 900 };
bench.params.swash = params.swash;
bench.params.rpm = params.rpm;

let psi = 0;

function update(dt) {
  const omega = (params.rpm * Math.PI * 2) / 60;
  psi = (psi + omega * dt) % (Math.PI * 2);

  const alpha = params.swash * Math.PI / 180;
  const tanA = Math.tan(alpha);
  rotor.rotation.x = psi;

  /* The plate leans over by the swash angle. */
  swash.rotation.z = alpha;

  /* Each piston stands out by what the tilted plane gives it at its own
     angle: the plane falls by tan(alpha) for every unit of radius, so
     the piston reaches R * tan(alpha) * cos(angle) further out. */
  const reach = R_BORE * tanA;
  for (let i = 0; i < pistons.length; i++) {
    const p = pistons[i];
    const global = p.angle + psi;
    const x = X_PLATE - reach * Math.cos(global) - 0.01 / Math.cos(alpha);
    p.group.position.x = x;
    /* The group turns with the rotor, so it is turned back to keep the
       pad square to the plate, which does not turn. */
    p.group.rotation.x = -psi;
    p.pad.rotation.z = -Math.PI / 2 + alpha;
  }

  const stroke = 2 * reach;
  const displacement = Z_PISTONS * (Math.PI / 4) * (BORE_R * BORE_R) * stroke;
  const flow = displacement * (params.rpm / 60) * 1000;

  bench.telemetry = [
    { name: 'Swash angle', value: params.swash, unit: 'deg',
      kind: 'derived' },
    { name: 'Stroke', value: Math.round(stroke * 1000), unit: 'mm',
      kind: 'derived' },
    { name: 'Displacement', value: Math.round(displacement * 1e6),
      unit: 'cm3/rev', kind: 'derived' },
    { name: 'Flow', value: Math.round(flow), unit: 'L/min',
      kind: 'derived' },
    { name: 'Piston 1 reach',
      value: Math.round(reach * Math.cos(pistons[0].angle + psi) * 1000),
      unit: 'mm', kind: 'derived' }
  ];
  bench.status = Math.round(params.rpm) + ' rpm, swash '
    + params.swash + ' deg, ' + Math.round(flow) + ' L/min';
}

window.jarvis.on('setParam', function (a) {
  if (a.name === 'swash') {
    params.swash = Math.max(0, Math.min(14, a.value));
  }
  if (a.name === 'rpm') {
    params.rpm = Math.max(0, Math.min(2400, a.value));
  }
});
window.jarvis.on('setParams', function (a) {
  const values = a.values || {};
  if (values.swash !== undefined) {
    params.swash = Math.max(0, Math.min(14, values.swash));
  }
  if (values.rpm !== undefined) {
    params.rpm = Math.max(0, Math.min(2400, values.rpm));
  }
});

bench.stage.onFrame(update);
bench.onState = function (state) { window.jarvis.set(state); };

bench.labels.add('swash-plate', 'Swash plate');
bench.labels.add('piston-1', 'Piston 1');
bench.labels.add('valve-plate', 'Valve plate');

bench.frame({ distance: 1.0 });
/* The pump lies along X, so look at it from the side, not down its axis. */
bench.stage.camera.position.set(0.15, 1.05, 4.6);
bench.stage.controls.target.set(0.15, -0.05, 0);
bench.stage.controls.update();

bench.start();
window.jarvis.ready();
