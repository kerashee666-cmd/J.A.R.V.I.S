/*
 * An inline four cylinder engine, with the mechanism actually working.
 *
 * The crank turns; every connecting rod follows the exact slider-crank
 * solution, and every piston rides at the end of its rod. The valves open
 * and close on the cycle their cylinder is on. Nothing here is a sine
 * wave pretending to be a mechanism.
 *
 * The numbers it reports are computed from that state, so they are marked
 * as derived or illustrative - never as measured.
 */
import { Workbench, THREE } from '/vendor/jarvis-workbench.js';
import {
  material, bevelBox, ring, chamferedCylinder, disc, shaft as shaftGeo,
  piston as pistonGeo, connectingRod, cylinderHead, valve, boltCircle,
  pipe, crankSlider, rpmToRadians
} from '/vendor/jarvis-three-kit.js';

const canvas = document.getElementById('stage');
const bench = new Workbench(canvas, {
  name: 'inline-four',
  quality: 'auto',
  background: 0x01060a,
  fov: 38
});
bench.bind(window.jarvis);

const A = bench.assembly;
const steel = material('steel');
const aluminium = material('aluminium');
const titanium = material('titanium');
const composite = material('composite');

/* --- the geometry of the engine --------------------------------- */

const CRANK_R = 0.42;      /* throw radius */
const ROD_L = 1.5;         /* connecting rod length */
const BORE_R = 0.46;
const SPACING = 1.05;
const CYL_Z = [-1.575, -0.525, 0.525, 1.575];
/* Paired crank throws and the cycle offsets produce firing order 1-3-4-2. */
const THROW_PHASE = [0, Math.PI, Math.PI, 0];
const CYCLE_OFFSET = [Math.PI * 2, Math.PI * 3, Math.PI, 0];

const crank = new THREE.Group();
const pins = [];
const rods = [];
const pistons = [];
const valves = [];

CYL_Z.forEach(function (z, i) {
  const phase = THROW_PHASE[i];

  /* The crank pin, a web on each side of it, and a counterweight. */
  const pin = new THREE.Mesh(shaftGeo(0.13, 0.62), steel);
  pin.rotation.x = Math.PI / 2;
  pin.position.set(Math.cos(phase) * CRANK_R, Math.sin(phase) * CRANK_R, z);
  pin.castShadow = true;
  crank.add(pin);
  pins.push(pin);

  [-0.36, 0.36].forEach(function (dz) {
    const web = new THREE.Mesh(bevelBox(0.62, 0.34, 0.16, 0.05), steel);
    web.position.set(Math.cos(phase) * CRANK_R * 0.55,
                     Math.sin(phase) * CRANK_R * 0.55, z + dz);
    web.rotation.z = phase;
    web.castShadow = true;
    web.receiveShadow = true;
    crank.add(web);
    const weight = new THREE.Mesh(
      new THREE.CylinderGeometry(0.26, 0.26, 0.13, 22, 1, false,
                                 Math.PI * 0.62, Math.PI * 1.76), steel);
    weight.position.set(Math.cos(phase + Math.PI) * CRANK_R * 0.42,
                        Math.sin(phase + Math.PI) * CRANK_R * 0.42, z + dz);
    weight.rotation.set(Math.PI / 2, 0, phase + Math.PI);
    weight.castShadow = true;
    crank.add(weight);
  });

  /* Main journals between the throws. */
  [-2.3, -1.05, 0, 1.05, 2.3].forEach(function (z) {
    const journal = new THREE.Mesh(shaftGeo(0.16, 0.42), steel);
    journal.rotation.x = Math.PI / 2;
    journal.position.set(0, 0, z);
    journal.castShadow = true;
    crank.add(journal);
  });
});
A.add('crankshaft', crank, { name: 'Crankshaft', kind: 'rotor',
                              explode: [0, -0.6, 0] });

/* The block: two side walls, a deck, a sump, and a bore per cylinder. */
const block = new THREE.Group();
[-2.35, 2.35].forEach(function (z) {
  const wall = new THREE.Mesh(bevelBox(1.15, 2.6, 0.34, 0.05), aluminium);
  wall.position.set(0, 1.25, z);
  wall.castShadow = true; wall.receiveShadow = true;
  block.add(wall);
});
const sump = new THREE.Mesh(bevelBox(1.05, 0.7, 5.0, 0.06), composite);
sump.position.set(0, -0.72, 0);
sump.castShadow = true; sump.receiveShadow = true;
block.add(sump);
const deck = new THREE.Mesh(bevelBox(1.05, 0.22, 4.9, 0.04), aluminium);
deck.position.set(0, 2.55, 0);
deck.castShadow = true; deck.receiveShadow = true;
block.add(deck);
A.add('block', block, { name: 'Cylinder block', kind: 'housing',
                         explode: [0, 0, 0] });

/* Each bore is its own inspectable subassembly, with a transparent chamber
   effect so the four-stroke sequence is legible when one cylinder is isolated. */
const sparkFlashes = [];
const flameFronts = [];
const intakeCharges = [];
const exhaustPulses = [];
const throwPins = [];
const cycleReadout = document.getElementById('cycle-readout');
CYL_Z.forEach(function (z, i) {
  const number = i + 1;
  const unit = new THREE.Group();
  unit.position.z = z;
  A.add('cylinder-' + number, unit, {
    name: 'Cylinder ' + number + ' combustion chamber',
    kind: 'cylinder',
    explode: [0, 0.3, (i - 1.5) * 0.18]
  });

  const liner = new THREE.Mesh(
    new THREE.CylinderGeometry(BORE_R + 0.07, BORE_R + 0.07, 1.65,
                               48, 1, true, Math.PI / 2, Math.PI * 1.5),
    titanium
  );
  liner.position.y = 1.7;
  liner.castShadow = true;
  liner.receiveShadow = true;
  unit.add(liner);

  const sparkPlug = new THREE.Group();
  const porcelain = new THREE.Mesh(
    new THREE.CylinderGeometry(0.055, 0.07, 0.28, 16), material('ceramic'));
  porcelain.position.y = 2.96;
  const hex = new THREE.Mesh(
    new THREE.CylinderGeometry(0.105, 0.105, 0.11, 6), steel);
  hex.position.y = 2.77;
  const threadedBody = new THREE.Mesh(
    new THREE.CylinderGeometry(0.048, 0.048, 0.18, 12), steel);
  threadedBody.position.y = 2.63;
  const electrode = new THREE.Mesh(
    new THREE.CylinderGeometry(0.014, 0.014, 0.08, 10), steel);
  electrode.position.y = 2.51;
  [porcelain, hex, threadedBody, electrode].forEach(function (part) {
    part.castShadow = true;
    sparkPlug.add(part);
  });
  A.add('spark-plug-' + number, sparkPlug, {
    name: 'Spark plug ' + number, kind: 'ignition', parent: 'cylinder-' + number,
    explode: [0, 1.0, 0]
  });

  const spark = new THREE.Mesh(
    new THREE.SphereGeometry(0.075, 12, 8),
    material('hot', { emissive: 0xffc247, emissiveIntensity: 3.2 })
  );
  spark.position.set(0, 2.48, 0);
  spark.visible = false;
  A.add('spark-' + number, spark, {
    name: 'Ignition spark ' + number, kind: 'ignition',
    parent: 'cylinder-' + number, explode: [0, 0.8, 0]
  });
  sparkFlashes.push(spark);

  const flame = new THREE.Mesh(
    new THREE.SphereGeometry(0.32, 18, 12),
    new THREE.MeshBasicMaterial({
      color: 0xff641c, transparent: true, opacity: 0.72,
      blending: THREE.AdditiveBlending, depthWrite: false
    })
  );
  flame.position.set(0, 2.26, 0);
  flame.visible = false;
  A.add('combustion-' + number, flame, {
    name: 'Combustion flame ' + number, kind: 'combustion',
    parent: 'cylinder-' + number, explode: [0, 0.9, 0]
  });
  flameFronts.push(flame);

  const charge = new THREE.Group();
  const chargeGeo = new THREE.SphereGeometry(0.035, 8, 6);
  const chargeMat = material('glass', {
    color: 0x35c9ff, emissive: 0x087ca0, emissiveIntensity: 0.8,
    transparent: true, opacity: 0.75
  });
  for (let p = 0; p < 9; p++) {
    const dot = new THREE.Mesh(chargeGeo, chargeMat);
    dot.userData.phase = p / 9;
    charge.add(dot);
  }
  A.add('fuel-air-' + number, charge, {
    name: 'Fuel-air charge ' + number, kind: 'mixture',
    parent: 'cylinder-' + number
  });
  intakeCharges.push(charge);

  const exhaust = new THREE.Group();
  const exhaustGeo = new THREE.SphereGeometry(0.045, 8, 6);
  const exhaustMat = material('titanium', {
    color: 0x8c969d, transparent: true, opacity: 0.52,
    emissive: 0x27323a, emissiveIntensity: 0.35
  });
  for (let p = 0; p < 7; p++) {
    const puff = new THREE.Mesh(exhaustGeo, exhaustMat);
    puff.userData.phase = p / 7;
    exhaust.add(puff);
  }
  A.add('exhaust-gas-' + number, exhaust, {
    name: 'Exhaust gas ' + number, kind: 'exhaust',
    parent: 'cylinder-' + number
  });
  exhaustPulses.push(exhaust);

  const throwPin = new THREE.Mesh(
    shaftGeo(0.12, 0.58), steel
  );
  throwPin.rotation.x = Math.PI / 2;
  throwPin.castShadow = true;
  A.add('crank-pin-' + number, throwPin, {
    name: 'Crank pin ' + number, kind: 'rotor',
    parent: 'cylinder-' + number
  });
  throwPins.push(throwPin);
});

/* The head: a block, four ports opening downward into the cylinders, and
   a cam cover on top. */
const head = new THREE.Group();
const headBlock = new THREE.Mesh(bevelBox(1.0, 0.44, 4.8, 0.04), aluminium);
headBlock.castShadow = true; headBlock.receiveShadow = true;
head.add(headBlock);
const camCover = new THREE.Mesh(bevelBox(0.86, 0.2, 4.6, 0.05), composite);
camCover.position.y = 0.3;
camCover.castShadow = true; camCover.receiveShadow = true;
head.add(camCover);
CYL_Z.forEach(function (z) {
  [-0.2, 0.2].forEach(function (dx) {
    const port = new THREE.Mesh(
      new THREE.CylinderGeometry(0.085, 0.085, 0.3, 14), titanium);
    port.position.set(dx, -0.3, z);
    port.castShadow = true;
    head.add(port);
  });
});
head.position.set(0, 2.82, 0);
A.add('head', head, { name: 'Cylinder head', kind: 'housing',
                      explode: [0, 0.9, 0] });

/* The moving parts: a piston and a rod per cylinder. */
CYL_Z.forEach(function (z, i) {
  const piston = pistonGeo({ radius: BORE_R - 0.02, height: 0.62,
                              grooves: 3, material: aluminium });
  piston.castShadow = true;
  A.add('piston-' + (i + 1), piston, {
    name: 'Piston ' + (i + 1), kind: 'piston',
    parent: 'cylinder-' + (i + 1), explode: [0, 1.5, 0]
  });
  pistons.push(piston);

  const rod = connectingRod({ length: ROD_L, bigEndRadius: 0.2,
                              smallEndRadius: 0.11, beamWidth: 0.13,
                              beamThickness: 0.08, material: titanium });
  rod.castShadow = true;
  A.add('rod-' + (i + 1), rod, {
    name: 'Con rod ' + (i + 1), kind: 'rod',
    parent: 'cylinder-' + (i + 1), explode: [0.9, 0.6, 0]
  });
  rods.push(rod);

  /* Two valves per cylinder, standing in the head. */
  [-0.2, 0.2].forEach(function (dx, k) {
    const v = valve({ stemRadius: 0.02, headRadius: 0.075, length: 0.42 });
    v.position.set(dx, 2.52, 0);
    v.castShadow = true;
    A.add('valve-' + (i + 1) + '-' + (k + 1), v, {
      name: (k === 0 ? 'Intake ' : 'Exhaust ') + (i + 1),
      kind: 'valve', parent: 'cylinder-' + (i + 1),
      explode: [0, 1.4, 0]
    });
    valves.push(v);
  });
});

/* The sump bolts, so the block reads as bolted together. */
const bolts = boltCircle({ count: 10, radius: 0.62, headRadius: 0.035,
                            headHeight: 0.03, y: -1.05, material: steel });
bolts.position.z = 0;
A.add('sump-bolts', bolts, { name: 'Sump bolts', kind: 'fastener',
                              parent: 'block', explode: [0, -0.8, 0] });

/* Manifolds, fuel delivery and the overhead cam make the assembly read as
   a complete automotive engine rather than four loose pistons. */
const intake = new THREE.Group();
const intakePlenum = new THREE.Mesh(
  bevelBox(0.42, 0.38, 4.25, 0.08), composite);
intakePlenum.position.set(-0.88, 2.72, 0);
intakePlenum.castShadow = true;
intake.add(intakePlenum);
CYL_Z.forEach(function (z) {
  intake.add(new THREE.Mesh(
    pipe([[-0.48, 2.57, z], [-0.62, 2.52, z],
          [-0.72, 2.61, z], [-0.72, 2.70, z]], 0.078, 20, 10),
    aluminium));
});
A.add('intake-manifold', intake, {
  name: 'Intake manifold and plenum', kind: 'manifold',
  explode: [-0.8, 0.45, 0]
});

const exhaust = new THREE.Group();
CYL_Z.forEach(function (z) {
  exhaust.add(new THREE.Mesh(
    pipe([[0.48, 2.55, z], [0.66, 2.48, z],
          [0.78, 2.57, z], [0.92, 2.76, z]], 0.073, 20, 10),
    material('titanium', { color: 0x9a5630, metalness: 0.72,
                           emissive: 0x241006, emissiveIntensity: 0.3 })));
});
exhaust.add(new THREE.Mesh(
  pipe([[0.92, 2.76, -2.0], [1.08, 2.72, -1.35],
        [1.12, 2.7, 0], [1.08, 2.72, 1.35],
        [0.92, 2.76, 2.0]], 0.11, 40, 12),
  steel));
A.add('exhaust-manifold', exhaust, {
  name: 'Exhaust manifold and collector', kind: 'manifold',
  explode: [1.0, 0.35, 0]
});

const fuelRail = new THREE.Group();
const rail = new THREE.Mesh(shaftGeo(0.07, 4.35), steel);
rail.rotation.x = Math.PI / 2;
rail.position.set(-0.38, 2.91, 0);
fuelRail.add(rail);
CYL_Z.forEach(function (z) {
  const injector = new THREE.Mesh(
    chamferedCylinder({ radius: 0.055, height: 0.28, segments: 16 }),
    material('brass'));
  injector.position.set(-0.38, 2.72, z);
  fuelRail.add(injector);
});
A.add('fuel-rail', fuelRail, {
  name: 'Fuel rail and injectors', kind: 'fuel-system',
  explode: [-0.45, 0.9, 0]
});

const camshaft = new THREE.Group();
const camAxle = new THREE.Mesh(shaftGeo(0.055, 4.8), steel);
camAxle.rotation.x = Math.PI / 2;
camAxle.position.set(0.22, 3.18, 0);
camshaft.add(camAxle);
CYL_Z.forEach(function (z) {
  [-0.2, 0.2].forEach(function (x, j) {
    const lobe = new THREE.Mesh(
      new THREE.SphereGeometry(0.105, 14, 10), titanium);
    lobe.scale.set(0.72, 1.0, 0.55);
    lobe.position.set(0.22 + x, 3.18, z + (j ? 0.12 : -0.12));
    camshaft.add(lobe);
  });
});
A.add('camshaft', camshaft, {
  name: 'Overhead camshaft and lobes', kind: 'rotor',
  explode: [0, 1.0, 0]
});

const accessoryDrive = new THREE.Group();
const crankPulley = new THREE.Mesh(shaftGeo(0.38, 0.18), steel);
crankPulley.rotation.x = Math.PI / 2;
crankPulley.position.set(0, -0.05, 2.58);
accessoryDrive.add(crankPulley);
const crankPulleyFace = new THREE.Mesh(disc(0.31, 0.08), aluminium);
crankPulleyFace.rotation.x = Math.PI / 2;
crankPulleyFace.position.set(0, -0.05, 2.71);
accessoryDrive.add(crankPulleyFace);

const alternator = new THREE.Group();
const alternatorBody = new THREE.Mesh(
  new THREE.CylinderGeometry(0.29, 0.29, 0.58, 24), composite);
alternatorBody.rotation.x = Math.PI / 2;
alternatorBody.position.set(1.02, 0.30, 2.48);
alternator.add(alternatorBody);
[-0.2, 0, 0.2].forEach(function (offset) {
  const fin = new THREE.Mesh(
    new THREE.TorusGeometry(0.29, 0.018, 8, 24), aluminium);
  fin.position.set(1.02, 0.30, 2.48 + offset);
  alternator.add(fin);
});
const alternatorPulley = new THREE.Mesh(shaftGeo(0.17, 0.14), steel);
alternatorPulley.rotation.x = Math.PI / 2;
alternatorPulley.position.set(1.02, 0.30, 2.84);
alternator.add(alternatorPulley);
accessoryDrive.add(alternator);

accessoryDrive.add(new THREE.Mesh(
  pipe([[-0.36, 0.04, 2.9], [-0.24, 0.47, 2.9],
        [0.2, 0.66, 2.9], [0.77, 0.67, 2.9],
        [1.3, 0.55, 2.9], [1.42, 0.20, 2.9],
        [1.30, -0.18, 2.9], [0.88, -0.39, 2.9],
        [0.25, -0.41, 2.9], [-0.28, -0.29, 2.9],
        [-0.36, 0.04, 2.9]], 0.04, 48, 10),
  material('rubber')));
A.add('accessory-drive', accessoryDrive, {
  name: 'Crank pulley, alternator and drive belt', kind: 'accessory',
  explode: [1.0, 0.2, 0.8]
});

const oilFilter = new THREE.Mesh(
  chamferedCylinder({ radius: 0.17, height: 0.42, segments: 24 }),
  material('composite', { color: 0x273945, metalness: 0.32 }));
oilFilter.position.set(0.82, -0.62, 1.82);
oilFilter.castShadow = true;
A.add('oil-filter', oilFilter, {
  name: 'Oil filter', kind: 'lubrication', explode: [1.0, -0.5, 0.4]
});

const starter = new THREE.Mesh(shaftGeo(0.22, 0.55), steel);
starter.rotation.x = Math.PI / 2;
starter.position.set(-0.88, -0.18, 2.48);
A.add('starter-motor', starter, {
  name: 'Starter motor', kind: 'electrical', explode: [-0.9, -0.3, 0.8]
});

/* --- the mechanism ---------------------------------------------- */

const params = { idle: 120, throttle: 0 };
bench.params.idle = params.idle;
bench.params.throttle = params.throttle;

let crankAngle = 0;

function valveLift(cycleAngle, kind) {
  /* Four strokes over 720 degrees. The intake opens around the top of
     the intake stroke, the exhaust around the top of the exhaust one. */
  const a = cycleAngle % (Math.PI * 4);
  const open = kind === 'intake' ? Math.PI * 0.5 : Math.PI * 3.5;
  const d = Math.abs(((a - open + Math.PI * 2) % (Math.PI * 4)) - Math.PI * 2);
  const width = Math.PI * 0.42;
  if (d > width) { return 0; }
  return Math.cos((d / width) * Math.PI * 0.5) * 0.11;
}

function update(dt) {
  /* Slow, illustrative RPM makes the four strokes readable on camera. */
  const targetRpm = params.idle + params.throttle * 900;
  params.rpm = params.rpm === undefined
    ? targetRpm : params.rpm + (targetRpm - params.rpm) * Math.min(1, dt * 0.8);
  crankAngle = (crankAngle + rpmToRadians(params.rpm) * dt) % (Math.PI * 4);

  crank.rotation.z = crankAngle;

  CYL_Z.forEach(function (z, i) {
    const theta = crankAngle + THROW_PHASE[i];
    const state = crankSlider(theta, CRANK_R, ROD_L, 0);

    /* The piston rides at the top of its rod. */
    pistons[i].position.y = state.pistonY;

    /* The rod goes from the crank pin to the piston pin. */
    rods[i].position.set(state.pinX, state.pinY, 0);
    rods[i].rotation.z = state.rodAngle;

    const cycle = (crankAngle + CYCLE_OFFSET[i]) % (Math.PI * 4);
    const stroke = Math.min(3, Math.floor(cycle / Math.PI));
    const phase = (cycle % Math.PI) / Math.PI;
    valves[i * 2].position.y = 2.52 - valveLift(cycle, 'intake');
    valves[i * 2 + 1].position.y = 2.52 - valveLift(cycle, 'exhaust');

    throwPins[i].position.set(state.pinX, state.pinY, 0);
    sparkFlashes[i].visible = cycle > Math.PI * 2 - 0.24
      && cycle < Math.PI * 2 + 0.42;

    const flame = flameFronts[i];
    flame.visible = stroke === 2;
    if (flame.visible) {
      const burn = Math.sin(phase * Math.PI);
      flame.scale.set(0.35 + burn * 1.15,
                      0.35 + burn * 0.85,
                      0.35 + burn * 1.15);
      flame.material.opacity = 0.35 + burn * 0.55;
    }

    const charge = intakeCharges[i];
    charge.visible = stroke === 0 || stroke === 1;
    charge.children.forEach(function (dot) {
      const t = (dot.userData.phase + phase) % 1;
      if (stroke === 0) {
        dot.position.set(-0.2 + t * 0.18,
                         2.62 - t * 0.58,
                         Math.sin(t * Math.PI * 2) * 0.12);
      } else {
        dot.position.set(-0.07 + t * 0.14,
                         2.32 + t * 0.19,
                         Math.sin(t * Math.PI * 2) * 0.055);
      }
    });

    const gas = exhaustPulses[i];
    gas.visible = stroke === 3;
    gas.children.forEach(function (puff) {
      const t = (puff.userData.phase + phase) % 1;
      puff.position.set(0.16 + t * 0.55,
                        2.54 + t * 0.72,
                        Math.cos(t * Math.PI * 2) * 0.10);
      puff.scale.setScalar(0.55 + t * 1.35);
    });
  });

  const cycleNames = ['intake', 'compression', 'power / combustion', 'exhaust'];
  const cylinderThreeCycle = (crankAngle + CYCLE_OFFSET[2]) % (Math.PI * 4);
  const cylinderThreeStroke = cycleNames[
    Math.min(3, Math.floor(cylinderThreeCycle / Math.PI))
  ];
  cycleReadout.textContent = 'Cylinder 3 · ' + cylinderThreeStroke;
  bench.telemetry = [
    { name: 'Engine speed', value: Math.round(params.rpm), unit: 'rpm',
      kind: 'illustrative' },
    { name: 'Cylinder 3 stroke', value: cylinderThreeStroke,
      unit: '', kind: 'illustrative' },
    { name: 'Cylinder 3 piston position',
      value: Number(pistons[2].position.y.toFixed(3)),
      unit: 'model units', kind: 'derived' }
  ];
  bench.status = Math.round(params.rpm) + ' rpm · cylinder 3: '
    + cylinderThreeStroke + ' · illustrative slow-motion cycle';
}

/* The page applies the parameters; the kit records them. Both run. */
window.jarvis.on('setParam', function (a) {
  if (a.name === 'idle') { params.idle = a.value; }
  if (a.name === 'throttle') { params.throttle = a.value; }
  if (a.name === 'demoCycleAngle') {
    const value = Number(a.value);
    if (Number.isFinite(value)) {
      crankAngle = ((value % (Math.PI * 4)) + Math.PI * 4) % (Math.PI * 4);
      params.rpm = params.idle + params.throttle * 900;
    }
  }
});
window.jarvis.on('setParams', function (a) {
  const values = a.values || {};
  if (values.idle !== undefined) { params.idle = values.idle; }
  if (values.throttle !== undefined) { params.throttle = values.throttle; }
});

bench.stage.onFrame(update);
bench.onState = function (state) { window.jarvis.set(state); };

bench.frame({ distance: 0.95 });
bench.start();
window.jarvis.ready();
