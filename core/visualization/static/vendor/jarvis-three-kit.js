/*
 * jarvis-three-kit.js - the shared library every generated 3D scene is
 * built from.
 *
 * The point of this file is that a generated visualization does not have to
 * write rendering code. It builds an assembly; the kit turns that assembly
 * into a lit, shadowed, anti-aliased scene at the display's own pixel
 * ratio, and gives JARVIS the controls to drive it.
 *
 * What is in here:
 *   Stage          renderer, camera, controls, lights, environment, the
 *                  animation loop, and the quality presets that adapt to
 *                  what the machine can actually keep up with
 *   materials      a small library of physically based metals and
 *                  composites, cached so the same material is shared
 *   geometry       the mechanical vocabulary - chamfered cylinders, bladed
 *                  rotor stages, finned barrels, gears, bolt circles,
 *                  pistons, connecting rods, crankshafts, combustor cans
 *   kinematics     the slider-crank equation, so a piston goes where a
 *                  piston goes
 *
 * Nothing here reaches the network, and nothing here knows about JARVIS
 * beyond the shape of a scene.
 */
import * as THREE from 'three';
import { OrbitControls } from '/vendor/OrbitControls.js';
import { RoomEnvironment } from '/vendor/RoomEnvironment.js';
import { RoundedBoxGeometry } from '/vendor/RoundedBoxGeometry.js';

export const VERSION = '2.0.0';
export { THREE };

/* ------------------------------------------------------------------ */
/* quality                                                             */
/* ------------------------------------------------------------------ */

export const QUALITY_PRESETS = {
  low: {
    pixelRatio: 0.75, shadows: false, shadowSize: 512,
    supersample: 1.0, roughnessMaps: false
  },
  medium: {
    pixelRatio: 1.0, shadows: true, shadowSize: 1024,
    supersample: 1.0, roughnessMaps: true
  },
  high: {
    pixelRatio: 1.5, shadows: true, shadowSize: 2048,
    supersample: 1.25, roughnessMaps: true
  }
};

const ORDER = ['low', 'medium', 'high'];

/* ------------------------------------------------------------------ */
/* materials                                                           */
/* ------------------------------------------------------------------ */

export const MAT = {
  steel:     { color: 0xb4c0c8, metalness: 0.92, roughness: 0.32 },
  aluminium: { color: 0xd4dce2, metalness: 0.86, roughness: 0.40 },
  titanium:  { color: 0x8d98a1, metalness: 0.88, roughness: 0.46 },
  copper:    { color: 0xc0763a, metalness: 0.95, roughness: 0.28 },
  brass:     { color: 0xc9a227, metalness: 0.90, roughness: 0.34 },
  composite: { color: 0x18242d, metalness: 0.12, roughness: 0.74 },
  ceramic:   { color: 0xe4e0d6, metalness: 0.00, roughness: 0.52 },
  rubber:    { color: 0x121619, metalness: 0.00, roughness: 0.94 },
  hot:       { color: 0x2b0d00, metalness: 0.25, roughness: 0.55,
               emissive: 0xff4a00, emissiveIntensity: 2.4 },
  glass:     { color: 0xbfeeff, metalness: 0.00, roughness: 0.06,
               transmission: 0.85, transparent: true, opacity: 0.45 }
};

const _materialCache = new Map();

/**
 * A shared material. The same kind of metal asked for twice is one
 * material, not two - which is most of what keeps the draw calls down.
 */
export function material(kind, overrides) {
  const spec = Object.assign({}, MAT[kind] || MAT.steel, overrides || {});
  const key = kind + '|' + JSON.stringify(spec);
  if (_materialCache.has(key)) { return _materialCache.get(key); }
  const params = Object.assign({ envMapIntensity: 0.9 }, spec);
  let made;
  if (spec.transmission !== undefined) {
    made = new THREE.MeshPhysicalMaterial(params);
  } else {
    made = new THREE.MeshStandardMaterial(params);
  }
  made.name = kind;
  _materialCache.set(key, made);
  return made;
}

export function materialCacheSize() { return _materialCache.size; }

let _roughMap = null;

/**
 * A brushed-metal roughness map, made once and shared. It is what stops a
 * metal reading as painted plastic.
 */
export function roughnessTexture() {
  if (_roughMap) { return _roughMap; }
  const size = 256;
  const canvas = document.createElement('canvas');
  canvas.width = size; canvas.height = size;
  const ctx = canvas.getContext('2d');
  const image = ctx.createImageData(size, size);
  for (let y = 0; y < size; y++) {
    const row = 168 + Math.floor(Math.random() * 70);
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const v = row + Math.floor(Math.random() * 18);
      image.data[i] = v; image.data[i + 1] = v;
      image.data[i + 2] = v; image.data[i + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.repeat.set(3, 3);
  _roughMap = texture;
  return texture;
}

/* ------------------------------------------------------------------ */
/* geometry                                                            */
/* ------------------------------------------------------------------ */

/** A box with rounded edges. The cheapest way to stop a model looking cheap. */
export function bevelBox(w, h, d, radius, segments) {
  const r = Math.min(radius === undefined ? 0.04 : radius,
                     Math.min(w, h, d) * 0.45);
  const geo = new RoundedBoxGeometry(w, h, d, segments || 2, r);
  return geo;
}

/** A lathe from a 2D profile given as [x, y] pairs. */
export function latheProfile(points, segments) {
  const pts = points.map(function (p) {
    return new THREE.Vector2(p[0], p[1]);
  });
  return new THREE.LatheGeometry(pts, segments || 48);
}

/**
 * A cylinder with chamfered edges, as a lathe. Chamfers are what catch the
 * light and make an edge read as machined rather than cut.
 */
export function chamferedCylinder(options) {
  const o = options || {};
  const rTop = o.rTop === undefined ? (o.radius || 1) : o.rTop;
  const rBottom = o.rBottom === undefined ? (o.radius || 1) : o.rBottom;
  const height = o.height === undefined ? 1 : o.height;
  const chamfer = o.chamfer === undefined ? 0.02 : o.chamfer;
  const segments = o.segments || 48;
  const half = height / 2;
  const c = Math.min(chamfer, Math.min(rTop, rBottom) * 0.4, half * 0.4);
  const profile = [
    [0, -half],
    [rBottom - c, -half],
    [rBottom, -half + c],
    [rTop, half - c],
    [rTop - c, half],
    [0, half]
  ];
  return latheProfile(profile, segments);
}

/** A hollow ring - a disc with a hole, chamfered on both faces. */
export function ring(rInner, rOuter, height, segments) {
  const half = height / 2;
  const c = Math.min(0.015, height * 0.3);
  return latheProfile([
    [rInner, -half],
    [rOuter - c, -half],
    [rOuter, -half + c],
    [rOuter, half - c],
    [rOuter - c, half],
    [rInner, half],
    [rInner, -half]
  ], segments || 48);
}

/** A solid disc with chamfered edges. */
export function disc(radius, thickness, segments) {
  return chamferedCylinder({ radius: radius, height: thickness,
                              chamfer: 0.012, segments: segments || 48 });
}

/** A cylinder used as a shaft, journal or stub. */
export function shaft(radius, length, segments) {
  return chamferedCylinder({ radius: radius, height: length,
                              chamfer: 0.008, segments: segments || 32 });
}

/** A pipe following a list of points. */
export function pipe(points, radius, tubular, radial) {
  const curve = new THREE.CatmullRomCurve3(
    points.map(function (p) { return new THREE.Vector3(p[0], p[1], p[2]); })
  );
  return new THREE.TubeGeometry(curve, tubular || 48, radius || 0.05,
                                 radial || 12, false);
}

/**
 * A gear, extruded from a real tooth profile. A cylinder with bumps on it
 * is not a gear.
 */
export function gear(teeth, radius, height, bore, toothDepth) {
  const count = teeth || 18;
  const outer = radius || 1;
  const root = outer - (toothDepth === undefined ? outer * 0.12 : toothDepth);
  const hole = bore === undefined ? outer * 0.2 : bore;
  const shape = new THREE.Shape();
  const step = Math.PI * 2 / count;
  for (let i = 0; i < count; i++) {
    const a = i * step;
    const points = [
      [a, root], [a + step * 0.18, root],
      [a + step * 0.30, outer], [a + step * 0.62, outer],
      [a + step * 0.74, root], [a + step * 0.94, root]
    ];
    for (let j = 0; j < points.length; j++) {
      const x = Math.cos(points[j][0]) * points[j][1];
      const y = Math.sin(points[j][0]) * points[j][1];
      if (i === 0 && j === 0) { shape.moveTo(x, y); }
      else { shape.lineTo(x, y); }
    }
  }
  shape.closePath();
  if (hole > 0) {
    const path = new THREE.Path();
    path.absarc(0, 0, hole, 0, Math.PI * 2, true);
    shape.holes.push(path);
  }
  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: height || 0.12, bevelEnabled: true,
    bevelSize: 0.004, bevelThickness: 0.004, bevelSegments: 1,
    curveSegments: 4
  });
  geo.rotateX(-Math.PI / 2);
  geo.translate(0, (height || 0.12) / 2, 0);
  geo.computeVertexNormals();
  return geo;
}

/**
 * A ring of bolt heads, drawn as one instanced mesh. A hundred bolts cost
 * one draw call, not a hundred.
 */
export function boltCircle(options) {
  const o = options || {};
  const count = o.count || 12;
  const radius = o.radius || 1;
  const headR = o.headRadius || 0.035;
  const headH = o.headHeight || 0.03;
  const geo = new THREE.CylinderGeometry(headR, headR * 0.94, headH, 6);
  const mesh = new THREE.InstancedMesh(geo, o.material || material('steel'),
                                       count);
  const matrix = new THREE.Matrix4();
  const position = new THREE.Vector3();
  const quaternion = new THREE.Quaternion();
  const scale = new THREE.Vector3(1, 1, 1);
  for (let i = 0; i < count; i++) {
    const a = (i / count) * Math.PI * 2;
    position.set(Math.cos(a) * radius, o.y || 0, Math.sin(a) * radius);
    quaternion.setFromEuler(new THREE.Euler(0, -a, 0));
    matrix.compose(position, quaternion, scale);
    mesh.setMatrixAt(i, matrix);
  }
  mesh.instanceMatrix.needsUpdate = true;
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

/**
 * A grid of rivets, also instanced.
 */
export function rivetField(options) {
  const o = options || {};
  const cols = o.cols || 6;
  const rows = o.rows || 3;
  const width = o.width || 1;
  const height = o.height || 0.5;
  const radius = o.radius || 0.014;
  const geo = new THREE.SphereGeometry(radius, 8, 6);
  const mesh = new THREE.InstancedMesh(geo, o.material || material('steel'),
                                       cols * rows);
  const matrix = new THREE.Matrix4();
  const position = new THREE.Vector3();
  const quaternion = new THREE.Quaternion();
  const scale = new THREE.Vector3(1, 1, 1);
  let index = 0;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const x = -width / 2 + (c + 0.5) * (width / cols);
      const y = -height / 2 + (r + 0.5) * (height / rows);
      position.set(x, y, (o.z === undefined ? 0 : o.z));
      matrix.compose(position, quaternion, scale);
      mesh.setMatrixAt(index, matrix);
      index++;
    }
  }
  mesh.instanceMatrix.needsUpdate = true;
  mesh.castShadow = true;
  return mesh;
}

/**
 * A barrel with cooling fins. The fins are one instanced mesh, so a
 * hundred-finned barrel is still cheap.
 */
export function finnedCylinder(options) {
  const o = options || {};
  const radius = o.radius || 0.5;
  const height = o.height || 1;
  const finCount = o.finCount || 28;
  const finDepth = o.finDepth || 0.05;
  const finThickness = o.finThickness || 0.018;
  const group = new THREE.Group();
  const body = new THREE.Mesh(
    chamferedCylinder({ radius: radius, height: height, chamfer: 0.01 }),
    o.material || material('aluminium'));
  body.castShadow = true; body.receiveShadow = true;
  group.add(body);
  const finGeo = new THREE.BoxGeometry(finDepth, height, finThickness);
  const fins = new THREE.InstancedMesh(finGeo, o.material || material('aluminium'),
                                       finCount);
  const matrix = new THREE.Matrix4();
  const position = new THREE.Vector3();
  const quaternion = new THREE.Quaternion();
  const scale = new THREE.Vector3(1, 1, 1);
  for (let i = 0; i < finCount; i++) {
    const a = (i / finCount) * Math.PI * 2;
    position.set(Math.cos(a) * (radius + finDepth / 2), 0,
                 Math.sin(a) * (radius + finDepth / 2));
    quaternion.setFromEuler(new THREE.Euler(0, -a, 0));
    matrix.compose(position, quaternion, scale);
    fins.setMatrixAt(i, matrix);
  }
  fins.instanceMatrix.needsUpdate = true;
  fins.castShadow = true;
  group.add(fins);
  return group;
}

/**
 * One blade, as an extruded aerofoil. Span along X, chord along Y,
 * thickness along Z.
 */
export function bladeGeometry(span, chord, thickness) {
  const shape = new THREE.Shape();
  shape.moveTo(0, 0);
  shape.bezierCurveTo(span * 0.22, chord * 0.86, span * 0.74, chord * 0.66,
                      span, 0);
  shape.bezierCurveTo(span * 0.74, -chord * 0.14, span * 0.22, -chord * 0.10,
                      0, 0);
  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: thickness, bevelEnabled: true, bevelSize: thickness * 0.35,
    bevelThickness: thickness * 0.35, bevelSegments: 1, curveSegments: 8
  });
  geo.translate(-span / 2, 0, -thickness / 2);
  geo.computeVertexNormals();
  return geo;
}

/**
 * A ring of blades around a hub - a compressor or turbine stage.
 */
export function bladeRing(options) {
  const o = options || {};
  const count = o.count || 24;
  const hubRadius = o.hubRadius || 0.5;
  const span = o.span || 0.35;
  const chord = o.chord || 0.22;
  const thickness = o.thickness || 0.025;
  const twist = o.twist === undefined ? 0.55 : o.twist;
  const group = new THREE.Group();
  const geo = bladeGeometry(span, chord, thickness);
  const mat = o.material || material('steel');
  for (let i = 0; i < count; i++) {
    const blade = new THREE.Mesh(geo, mat);
    blade.castShadow = true;
    blade.receiveShadow = true;
    const holder = new THREE.Group();
    holder.rotation.y = (i / count) * Math.PI * 2;
    blade.position.x = hubRadius + span / 2;
    blade.rotation.x = twist;
    holder.add(blade);
    group.add(holder);
  }
  return group;
}

/**
 * A whole rotor stage: the disc the blades sit on, the blades, and the
 * shroud they run inside.
 */
export function bladeStage(options) {
  const o = options || {};
  const group = new THREE.Group();
  const discR = o.discRadius || 0.6;
  const discT = o.discThickness || 0.08;
  const hub = new THREE.Mesh(disc(discR, discT), o.material || material('titanium'));
  hub.castShadow = true; hub.receiveShadow = true;
  group.add(hub);
  const blades = bladeRing({
    count: o.count || 24,
    hubRadius: o.hubRadius || discR * 0.72,
    span: o.span || 0.3,
    chord: o.chord || 0.2,
    thickness: o.thickness || 0.02,
    twist: o.twist,
    material: o.bladeMaterial || o.material || material('steel')
  });
  group.add(blades);
  if (o.shroud !== false) {
    const shroud = new THREE.Mesh(
      ring(discR * 0.86, discR * 1.16, discT * 2.4),
      o.shroudMaterial || material('composite'));
    shroud.castShadow = true; shroud.receiveShadow = true;
    group.add(shroud);
  }
  group.userData.blades = blades;
  return group;
}

/**
 * A combustor: an annular can with fuel nozzles and a dilution ring.
 */
export function combustorCan(options) {
  const o = options || {};
  const outer = o.outerRadius || 0.6;
  const inner = o.innerRadius || 0.42;
  const length = o.length || 0.7;
  const group = new THREE.Group();
  const can = new THREE.Mesh(ring(inner, outer, length),
                             o.material || material('titanium'));
  can.castShadow = true; can.receiveShadow = true;
  group.add(can);
  const nozzleCount = o.nozzleCount || 14;
  const nozzleGeo = new THREE.CylinderGeometry(0.016, 0.026, 0.09, 8);
  const nozzles = new THREE.InstancedMesh(nozzleGeo,
                                          material('steel'), nozzleCount);
  const matrix = new THREE.Matrix4();
  const position = new THREE.Vector3();
  const quaternion = new THREE.Quaternion();
  const scale = new THREE.Vector3(1, 1, 1);
  for (let i = 0; i < nozzleCount; i++) {
    const a = (i / nozzleCount) * Math.PI * 2;
    position.set(Math.cos(a) * (inner + 0.02), -length * 0.28,
                 Math.sin(a) * (inner + 0.02));
    quaternion.setFromEuler(new THREE.Euler(0, 0, Math.PI / 2));
    matrix.compose(position, quaternion, scale);
    nozzles.setMatrixAt(i, matrix);
  }
  nozzles.instanceMatrix.needsUpdate = true;
  nozzles.castShadow = true;
  group.add(nozzles);
  if (o.flame !== false) {
    const flame = new THREE.Mesh(
      new THREE.CylinderGeometry(inner * 0.96, inner * 0.96, length * 0.72, 24,
                                 1, true),
      material('hot', { side: THREE.DoubleSide, transparent: true,
                        opacity: 0.32, depthWrite: false }));
    group.add(flame);
    group.userData.flame = flame;
  }
  return group;
}

/** A piston: crown, ring grooves, skirt and a wrist pin boss. */
export function piston(options) {
  const o = options || {};
  const radius = o.radius || 0.4;
  const height = o.height || 0.5;
  const group = new THREE.Group();
  const body = new THREE.Mesh(
    chamferedCylinder({ radius: radius, height: height, chamfer: 0.018 }),
    o.material || material('aluminium'));
  body.castShadow = true; body.receiveShadow = true;
  group.add(body);
  const grooveCount = o.grooves === undefined ? 3 : o.grooves;
  for (let i = 0; i < grooveCount; i++) {
    const y = height * 0.22 - i * 0.045;
    const groove = new THREE.Mesh(
      new THREE.TorusGeometry(radius * 0.995, 0.011, 6, 28),
      material('composite'));
    groove.rotation.x = Math.PI / 2;
    groove.position.y = y;
    group.add(groove);
  }
  const pin = new THREE.Mesh(
    new THREE.CylinderGeometry(radius * 0.13, radius * 0.13, radius * 1.9, 12),
    material('steel'));
  pin.rotation.z = Math.PI / 2;
  pin.castShadow = true;
  group.add(pin);
  return group;
}

/**
 * A connecting rod: big end, small end and the beam between them.
 */
export function connectingRod(options) {
  const o = options || {};
  const length = o.length || 1.2;
  const bigR = o.bigEndRadius || 0.18;
  const smallR = o.smallEndRadius || 0.1;
  const beamW = o.beamWidth || 0.11;
  const beamT = o.beamThickness || 0.07;
  const group = new THREE.Group();
  const mat = o.material || material('titanium');
  const big = new THREE.Mesh(ring(bigR * 0.55, bigR, beamT * 1.6), mat);
  big.rotation.x = Math.PI / 2;
  big.castShadow = true; big.receiveShadow = true;
  group.add(big);
  const small = new THREE.Mesh(ring(smallR * 0.5, smallR, beamT * 1.4), mat);
  small.rotation.x = Math.PI / 2;
  small.position.y = length;
  small.castShadow = true; small.receiveShadow = true;
  group.add(small);
  const beam = new THREE.Mesh(bevelBox(bigR * 1.4, length, beamW, 0.02),
                               mat);
  beam.position.y = length / 2;
  beam.castShadow = true; beam.receiveShadow = true;
  group.add(beam);
  const bigBearing = new THREE.Mesh(
    new THREE.TorusGeometry(bigR * 0.78, 0.022, 8, 20), material('brass'));
  bigBearing.rotation.x = Math.PI / 2;
  group.add(bigBearing);
  const smallBearing = new THREE.Mesh(
    new THREE.TorusGeometry(smallR * 0.72, 0.018, 8, 16), material('brass'));
  smallBearing.rotation.x = Math.PI / 2;
  smallBearing.position.y = length;
  group.add(smallBearing);
  return group;
}

/**
 * A crankshaft: journals, webs, counterweights and throws.
 */
export function crankshaft(options) {
  const o = options || {};
  const throws = o.throws || 4;
  const crankR = o.crankRadius || 0.28;
  const journalR = o.journalRadius || 0.11;
  const spacing = o.spacing || 0.62;
  const group = new THREE.Group();
  const steel = material('steel');
  const webGeo = bevelBox(journalR * 2.6, crankR * 1.5, journalR * 1.1, 0.02);
  const counterGeo = new THREE.CylinderGeometry(crankR * 1.15, crankR * 1.15,
                                                 journalR * 0.8, 20, 1, false,
                                                 Math.PI * 0.25, Math.PI * 1.5);
  for (let i = 0; i < throws; i++) {
    const y = (i - (throws - 1) / 2) * spacing;
    const angle = (i % 2 === 0) ? 0 : Math.PI;
    const pin = new THREE.Mesh(shaft(journalR, journalR * 2.4), steel);
    pin.position.set(Math.cos(angle) * crankR, y, Math.sin(angle) * crankR);
    pin.rotation.x = Math.PI / 2;
    pin.rotation.z = angle;
    pin.castShadow = true;
    group.add(pin);
    for (let w = 0; w < 2; w++) {
      const web = new THREE.Mesh(webGeo, steel);
      web.position.set(0, y + (w === 0 ? -journalR * 1.3 : journalR * 1.3), 0);
      web.rotation.y = angle;
      web.castShadow = true; web.receiveShadow = true;
      group.add(web);
      const counter = new THREE.Mesh(counterGeo, steel);
      counter.position.copy(web.position);
      counter.rotation.set(Math.PI / 2, 0, angle + Math.PI);
      counter.castShadow = true;
      group.add(counter);
    }
  }
  const main = new THREE.Mesh(shaft(journalR * 1.15, spacing * (throws + 1)),
                               steel);
  main.castShadow = true;
  group.add(main);
  group.userData.crankRadius = crankR;
  group.userData.throws = throws;
  group.userData.spacing = spacing;
  return group;
}

/** A cylinder head: a block with ports and a cam cover. */
export function cylinderHead(options) {
  const o = options || {};
  const width = o.width || 0.7;
  const height = o.height || 0.4;
  const depth = o.depth || 0.6;
  const group = new THREE.Group();
  const block = new THREE.Mesh(bevelBox(width, height, depth, 0.025),
                               o.material || material('aluminium'));
  block.castShadow = true; block.receiveShadow = true;
  group.add(block);
  const portCount = o.ports || 4;
  for (let i = 0; i < portCount; i++) {
    const x = (i - (portCount - 1) / 2) * (width / portCount);
    const port = new THREE.Mesh(
      new THREE.CylinderGeometry(o.portRadius || 0.09, o.portRadius || 0.09,
                                 0.12, 14), material('composite'));
    port.rotation.z = Math.PI / 2;
    port.position.set(x, height * 0.5 + 0.02, 0);
    port.castShadow = true;
    group.add(port);
  }
  const cover = new THREE.Mesh(bevelBox(width * 0.9, 0.12, depth * 0.85, 0.02),
                                material('composite'));
  cover.position.y = height * 0.5 + 0.1;
  cover.castShadow = true; cover.receiveShadow = true;
  group.add(cover);
  return group;
}

/** A poppet valve: stem, head and spring seat. */
export function valve(options) {
  const o = options || {};
  const stemR = o.stemRadius || 0.018;
  const headR = o.headRadius || 0.06;
  const length = o.length || 0.3;
  const group = new THREE.Group();
  const stem = new THREE.Mesh(
    new THREE.CylinderGeometry(stemR, stemR, length, 10), material('steel'));
  stem.position.y = length / 2;
  stem.castShadow = true;
  group.add(stem);
  const head = new THREE.Mesh(
    new THREE.CylinderGeometry(headR, headR * 0.85, 0.022, 14),
    material('steel'));
  head.castShadow = true;
  group.add(head);
  return group;
}

/** A flange: a ring with a bolt circle. */
export function flange(options) {
  const o = options || {};
  const group = new THREE.Group();
  const plate = new THREE.Mesh(ring(o.bore || 0.3, o.radius || 0.6, o.thickness || 0.06),
                               o.material || material('steel'));
  plate.castShadow = true; plate.receiveShadow = true;
  group.add(plate);
  if (o.bolts) {
    const bolts = boltCircle({
      count: o.bolts, radius: (o.radius || 0.6) * 0.82,
      headRadius: 0.03, headHeight: 0.028, y: (o.thickness || 0.06) / 2 + 0.014,
      material: material('steel')
    });
    group.add(bolts);
  }
  return group;
}

/* ------------------------------------------------------------------ */
/* kinematics                                                          */
/* ------------------------------------------------------------------ */

/**
 * The slider-crank equation.
 *
 * A crank of radius r turns about the origin; a connecting rod of length L
 * joins the crank pin to a piston that can only move along a line a
 * distance d from the crank axis. This returns where the piston is and
 * what angle the rod is at, for a crank angle in radians.
 */
export function crankSlider(angle, crankRadius, rodLength, offset) {
  const r = crankRadius;
  const L = rodLength;
  const d = offset || 0;
  const sin = Math.sin(angle);
  const cos = Math.cos(angle);
  const pinX = r * cos;
  const pinY = r * sin;
  const dx = d - pinX;
  const reach = L * L - dx * dx;
  const pistonY = pinY + Math.sqrt(Math.max(reach, 1e-8));
  const rodAngle = Math.atan2(pinX - d, pistonY - pinY);
  return {
    pistonY: pistonY,
    pinX: pinX,
    pinY: pinY,
    rodAngle: rodAngle,
    rodLength: L
  };
}

/** Revolutions per minute into radians per second. */
export function rpmToRadians(rpm) { return (rpm * 2 * Math.PI) / 60; }

/* ------------------------------------------------------------------ */
/* the stage                                                           */
/* ------------------------------------------------------------------ */

/**
 * The renderer, the camera, the lights and the loop.
 */
export class Stage {
  constructor(canvas, options) {
    const o = options || {};
    this.canvas = canvas;
    this.options = Object.assign({
      background: 0x01060a,
      fov: 42,
      near: 0.05,
      far: 400,
      quality: 'auto',
      environment: true,
      exposure: 1.05,
      shadows: true,
      ground: true,
      maxPixelRatio: 2,
      supersample: 1,
      damping: 0.075,
      minDistance: 0.4,
      maxDistance: 250,
      fogNear: 0,
      fogFar: 0
    }, o);

    this.renderer = new THREE.WebGLRenderer({
      canvas: canvas,
      antialias: true,
      powerPreference: 'high-performance',
      stencil: false,
      alpha: false
    });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = this.options.exposure;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.renderer.setClearColor(this.options.background, 1);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(this.options.background);

    this.camera = new THREE.PerspectiveCamera(this.options.fov, 1,
                                              this.options.near,
                                              this.options.far);
    this.camera.position.set(3.2, 2.1, 4.4);

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = this.options.damping;
    this.controls.minDistance = this.options.minDistance;
    this.controls.maxDistance = this.options.maxDistance;
    this.controls.target.set(0, 0, 0);

    this.clock = new THREE.Clock();
    this.fps = 0;
    this.running = false;
    this.frameHooks = [];
    this.alwaysHooks = [];
    this.paused = false;
    this._window = [];
    this._lastAdapt = 0;
    this._ceiling = this.options.quality === 'auto' ? 'high' : this.options.quality;
    this._quality = 'medium';
    this._envMap = null;

    this._buildLights();
    if (this.options.environment) { this._buildEnvironment(); }
    if (this.options.ground) { this._buildGround(); }
    this.setQuality(this.options.quality);
    this.resize();
  }

  _buildLights() {
    const hemi = new THREE.HemisphereLight(0x9fd8ff, 0x0a1014, 0.55);
    this.scene.add(hemi);
    this._hemi = hemi;

    const key = new THREE.DirectionalLight(0xfff4e2, 2.1);
    key.position.set(6, 9, 7);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    key.shadow.bias = -0.0006;
    key.shadow.normalBias = 0.02;
    this.scene.add(key);
    this.scene.add(key.target);
    this._key = key;

    const rim = new THREE.DirectionalLight(0x66c8ff, 0.9);
    rim.position.set(-7, 4, -6);
    this.scene.add(rim);
    this._rim = rim;

    const fill = new THREE.DirectionalLight(0xff9a4a, 0.35);
    fill.position.set(2, -5, 3);
    this.scene.add(fill);
    this._fill = fill;
  }

  _buildEnvironment() {
    try {
      const pmrem = new THREE.PMREMGenerator(this.renderer);
      pmrem.compileEquirectangularShader();
      const room = new RoomEnvironment();
      this._envMap = pmrem.fromScene(room, 0.04).texture;
      this.scene.environment = this._envMap;
      if (room.dispose) { room.dispose(); }
      pmrem.dispose();
    } catch (err) {
      console.warn('no environment map; using the lights alone', err);
    }
  }

  _buildGround() {
    const shadowPlane = new THREE.Mesh(
      new THREE.PlaneGeometry(400, 400),
      new THREE.ShadowMaterial({ opacity: 0.45 }));
    shadowPlane.rotation.x = -Math.PI / 2;
    shadowPlane.receiveShadow = true;
    this.scene.add(shadowPlane);
    this._ground = shadowPlane;

    const grid = new THREE.GridHelper(40, 80, 0x0f4060, 0x08202c);
    grid.material.transparent = true;
    grid.material.opacity = 0.45;
    this.scene.add(grid);
    this._grid = grid;
  }

  /** The pixel ratio the renderer is actually using. */
  _applyPixelRatio() {
    const preset = QUALITY_PRESETS[this._quality] || QUALITY_PRESETS.medium;
    const dpr = Math.min(window.devicePixelRatio || 1, this.options.maxPixelRatio);
    const ratio = Math.max(0.6, Math.min(dpr * preset.pixelRatio * preset.supersample,
                                        this.options.maxPixelRatio * 1.5));
    this.renderer.setPixelRatio(ratio);
    this.pixelRatio = ratio;
  }

  /** low, medium or high - and 'auto', which finds its own level. */
  setQuality(preset) {
    const name = QUALITY_PRESETS[preset] ? preset : 'medium';
    const p = QUALITY_PRESETS[name];
    this._quality = name;
    const wantShadows = this.options.shadows && p.shadows;
    this.renderer.shadowMap.enabled = wantShadows;
    this._key.castShadow = wantShadows;
    if (this._key.shadow.map) {
      this._key.shadow.map.dispose();
      this._key.shadow.map = null;
    }
    this._key.shadow.mapSize.set(p.shadowSize, p.shadowSize);
    this._applyPixelRatio();
    this.resize();
    if (this.onQuality) { this.onQuality(name); }
    return name;
  }

  get quality() { return this._quality; }

  resize() {
    const w = Math.max(1, this.canvas.clientWidth || this.canvas.width || 1);
    const h = Math.max(1, this.canvas.clientHeight || this.canvas.height || 1);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
  }

  /**
   * Put the camera where the object reads best: three-quarter view, the
   * whole thing in frame, and a shadow camera that fits it.
   */
  frame(object, options) {
    const o = options || {};
    const box = new THREE.Box3().setFromObject(object);
    if (box.isEmpty()) { return null; }
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const radius = Math.max(size.x, size.y, size.z) * 0.5;
    // A bounding sphere frames a ball. A machine is long and thin, and a
    // sphere would leave it small in the middle of the screen. The box is
    // measured along the axes of the camera instead, so a long part is
    // framed by its length and not by its diagonal.
    const vFov = this.camera.fov * Math.PI / 180;
    const hFov = 2 * Math.atan(Math.tan(vFov / 2) * Math.max(this.camera.aspect, 0.2));
    const dir = new THREE.Vector3(1.0, 0.40, 0.46).normalize();
    const right = new THREE.Vector3().crossVectors(dir,
      new THREE.Vector3(0, 1, 0)).normalize();
    const up = new THREE.Vector3().crossVectors(right, dir).normalize();
    const half = size.clone().multiplyScalar(0.5);
    const halfW = Math.abs(right.x) * half.x + Math.abs(right.y) * half.y
                + Math.abs(right.z) * half.z;
    const halfH = Math.abs(up.x) * half.x + Math.abs(up.y) * half.y
                + Math.abs(up.z) * half.z;
    const halfD = Math.abs(dir.x) * half.x + Math.abs(dir.y) * half.y
                + Math.abs(dir.z) * half.z;
    const fitH = halfW / Math.tan(hFov / 2);
    const fitV = halfH / Math.tan(vFov / 2);
    const factor = o.distance || 1.08;
    const distance = Math.max(fitH, fitV) * factor + halfD;
    this.camera.position.copy(center).addScaledVector(dir, distance);
    this.camera.near = Math.max(0.01, distance / 600);
    this.camera.far = distance * 24 + 200;
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(center);
    this.controls.minDistance = Math.max(0.05, radius * 0.15);
    this.controls.maxDistance = distance * 5;
    this.controls.update();

    const reach = radius * 1.5 + 0.25;
    const cam = this._key.shadow.camera;
    cam.left = -reach; cam.right = reach;
    cam.top = reach; cam.bottom = -reach;
    cam.near = 0.05; cam.far = distance * 3 + reach;
    cam.updateProjectionMatrix();
    this._key.position.copy(center).add(new THREE.Vector3(reach * 1.3,
                                                         reach * 2.1,
                                                         reach * 1.1));
    this._key.target.position.copy(center);
    this._key.target.updateMatrixWorld();

    if (this._ground) { this._ground.position.y = box.min.y - radius * 0.015; }
    if (this._grid) { this._grid.position.y = box.min.y + 0.002; }
    this.center = center;
    this.radius = radius;
    this.distance = distance;
    return { center: center, radius: radius, distance: distance };
  }

  onFrame(fn, always) {
    if (always) { this.alwaysHooks.push(fn); }
    else { this.frameHooks.push(fn); }
  }

  /** Run the page's own hooks once, with a chosen step. */
  runHooks(dt) {
    for (let i = 0; i < this.frameHooks.length; i++) {
      try { this.frameHooks[i](dt, this); }
      catch (err) { console.error('frame hook failed', err); }
    }
  }

  start() {
    if (this.running) { return; }
    this.running = true;
    this.clock.start();
    const loop = () => {
      if (!this.running) { return; }
      this._raf = requestAnimationFrame(loop);
      const dt = Math.min(this.clock.getDelta(), 0.1);
      this.controls.update();
      if (!this.paused) {
        for (let i = 0; i < this.frameHooks.length; i++) {
          try { this.frameHooks[i](dt, this); }
          catch (err) { console.error('frame hook failed', err); }
        }
      }
      for (let i = 0; i < this.alwaysHooks.length; i++) {
        try { this.alwaysHooks[i](dt, this); }
        catch (err) { console.error('frame hook failed', err); }
      }
      this.renderer.render(this.scene, this.camera);
      this._tick(dt);
    };
    this._raf = requestAnimationFrame(loop);
  }

  stop() {
    this.running = false;
    if (this._raf) { cancelAnimationFrame(this._raf); }
  }

  _tick(dt) {
    this._window.push(dt);
    if (this._window.length > 40) { this._window.shift(); }
    let sum = 0;
    for (let i = 0; i < this._window.length; i++) { sum += this._window[i]; }
    this.fps = sum > 0 ? this._window.length / sum : 0;
    if (this.options.quality === 'auto') { this._adapt(); }
  }

  /**
   * When the machine cannot keep up, step the quality down; when it can,
   * step back up. Only down is automatic unless the ceiling was raised by
   * hand.
   */
  _adapt() {
    const now = performance.now();
    if (now - this._lastAdapt < 2600) { return; }
    if (this.fps <= 0) { return; }
    const index = ORDER.indexOf(this._quality);
    if (this.fps < 26 && index > 0) {
      this._lastAdapt = now;
      this.setQuality(ORDER[index - 1]);
    } else if (this.fps > 56 && index < ORDER.indexOf(this._ceiling)) {
      this._lastAdapt = now;
      this.setQuality(ORDER[index + 1]);
    }
  }

  /** What the renderer is actually doing. */
  metrics() {
    const info = this.renderer.info;
    return {
      fps: Math.round(this.fps * 10) / 10,
      drawCalls: info.render.calls,
      triangles: info.render.triangles,
      geometries: info.memory.geometries,
      textures: info.memory.textures,
      programs: info.programs ? info.programs.length : 0,
      quality: this._quality,
      pixelRatio: Math.round((this.pixelRatio || 1) * 100) / 100
    };
  }

  dispose() {
    this.stop();
    disposeObject(this.scene);
    if (this._envMap) { this._envMap.dispose(); }
    this.renderer.dispose();
  }
}

/** Let go of everything a subtree owns. */
export function disposeObject(object) {
  if (!object) { return; }
  object.traverse(function (node) {
    if (node.geometry) { node.geometry.dispose(); }
    const mat = node.material;
    if (!mat) { return; }
    const list = Array.isArray(mat) ? mat : [mat];
    for (let i = 0; i < list.length; i++) {
      const m = list[i];
      for (const key in m) {
        const value = m[key];
        if (value && value.isTexture) { value.dispose(); }
      }
      m.dispose();
    }
  });
}
