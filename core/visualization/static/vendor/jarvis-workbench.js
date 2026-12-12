/*
 * jarvis-workbench.js - the framework a generated scene is built on.
 *
 * The kit draws; this decides what the drawing means and what can be done
 * to it. It holds the assembly, its hierarchy and its parts, and it
 * implements the commands JARVIS sends: isolate, explode, section, select,
 * highlight, measure, quality and the rest.
 *
 * A generated page therefore says what the machine is made of and how it
 * moves. Everything else - how it is lit, how it is framed, what "isolate
 * the compressor" means - is here, once, for every scene.
 */
import * as THREE from 'three';
import {
  Stage, material, roughnessTexture, crankSlider, rpmToRadians
} from '/vendor/jarvis-three-kit.js';

export { THREE };

const clamp = function (value, low, high) {
  return value < low ? low : (value > high ? high : value);
};

/* ------------------------------------------------------------------ */
/* assembly                                                            */
/* ------------------------------------------------------------------ */

/**
 * The scene as a set of named parts.
 *
 * Every part has an id, and the id is how every command addresses it. The
 * parts form a tree, so a subassembly can be isolated, exploded or hidden
 * as one thing.
 */
export class Assembly {
  constructor(name) {
    this.name = name || 'assembly';
    this.root = new THREE.Group();
    this.root.name = this.name;
    this._parts = new Map();
  }

  /**
   * Add a part. The options may carry a name, a kind, the id of its
   * parent, and the direction it moves when the assembly is exploded.
   */
  add(id, object, options) {
    const o = options || {};
    const key = String(id);
    const record = {
      id: key,
      name: o.name || key,
      kind: o.kind || 'part',
      parent: o.parent || null,
      explode: o.explode || [0, 0, 0],
      object: object,
      home: object.position.clone(),
      visible: true,
      opacity: 1,
      label: o.label === undefined ? null : o.label,
      ownedMaterials: null
    };
    object.userData.jarvisId = key;
    object.userData.jarvisName = record.name;
    object.userData.jarvisKind = record.kind;
    object.name = record.name;
    if (o.parent && this._parts.has(o.parent)) {
      this._parts.get(o.parent).object.add(object);
    } else {
      this.root.add(object);
    }
    this._parts.set(key, record);
    return record;
  }

  part(id) { return this._parts.get(String(id)) || null; }
  object(id) { const r = this.part(id); return r ? r.object : null; }
  ids() { return Array.from(this._parts.keys()); }
  records() { return Array.from(this._parts.values()); }

  /** The parts as the HUD wants them. */
  scene() {
    return this.records().map(function (r) {
      return {
        id: r.id,
        name: r.name,
        kind: r.kind,
        visible: r.visible !== false,
        opacity: r.opacity
      };
    });
  }

  /** The parts as a tree. */
  hierarchy() {
    const nodes = new Map();
    this.records().forEach(function (r) {
      nodes.set(r.id, {
        id: r.id, name: r.name, kind: r.kind,
        visible: r.visible !== false, children: []
      });
    });
    const roots = [];
    this.records().forEach(function (r) {
      const node = nodes.get(r.id);
      if (r.parent && nodes.has(r.parent)) {
        nodes.get(r.parent).children.push(node);
      } else {
        roots.push(node);
      }
    });
    return roots;
  }

  /** Every part under one part, itself included. */
  descendants(id) {
    const found = [];
    const self = this;
    const walk = function (partId) {
      const record = self.part(partId);
      if (!record) { return; }
      found.push(record);
      self.records().forEach(function (other) {
        if (other.parent === partId) { walk(other.id); }
      });
    };
    walk(String(id));
    return found;
  }

  /**
   * A part's own copy of its materials, so changing its opacity or its
   * highlight does not change every other part made of the same metal.
   */
  ownMaterials(record) {
    if (record.ownedMaterials) { return record.ownedMaterials; }
    const owned = [];
    record.object.traverse(function (node) {
      if (!node.material) { return; }
      const list = Array.isArray(node.material) ? node.material : [node.material];
      const copies = list.map(function (m) {
        const copy = m.clone();
        copy.transparent = true;
        owned.push(copy);
        return copy;
      });
      node.material = Array.isArray(node.material) ? copies : copies[0];
    });
    record.ownedMaterials = owned;
    return owned;
  }
}

/* ------------------------------------------------------------------ */
/* exploded view                                                       */
/* ------------------------------------------------------------------ */

/**
 * Pulls an assembly apart. Each part knows which way it goes; the factor
 * is how far along it is, from assembled to fully apart.
 */
export class ExplodedView {
  constructor(assembly) {
    this.assembly = assembly;
    this.factor = 0;
    this.target = 0;
    this.speed = 3.0;
  }

  setFactor(value) {
    this.target = clamp(Number(value) || 0, 0, 1);
  }

  update(dt) {
    const gap = this.target - this.factor;
    if (Math.abs(gap) < 0.0005) {
      if (this.factor !== this.target) {
        this.factor = this.target;
        this.apply();
      }
      return;
    }
    this.factor += Math.sign(gap) * Math.min(Math.abs(gap), this.speed * dt);
    this.apply();
  }

  apply() {
    const self = this;
    this.assembly.records().forEach(function (r) {
      const e = r.explode || [0, 0, 0];
      r.object.position.set(
        r.home.x + e[0] * self.factor,
        r.home.y + e[1] * self.factor,
        r.home.z + e[2] * self.factor
      );
    });
  }
}

/* ------------------------------------------------------------------ */
/* section view                                                         */
/* ------------------------------------------------------------------ */

/**
 * Cuts the model open with a clipping plane, so the inside can be seen.
 */
export class SectionView {
  constructor(stage) {
    this.stage = stage;
    this.enabled = false;
    this.axis = 'x';
    this.position = 0;
    this.target = 0;
    this.speed = 4.0;
    this.plane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0);
  }

  setEnabled(on, axis, position) {
    if (axis) { this.axis = axis; }
    if (position !== undefined && position !== null) {
      this.position = Number(position);
      this.target = this.position;
    }
    this.enabled = on !== false;
    this.apply();
  }

  update(dt) {
    if (!this.enabled) { return; }
    const gap = this.target - this.position;
    if (Math.abs(gap) > 0.0005) {
      this.position += Math.sign(gap) * Math.min(Math.abs(gap), this.speed * dt);
      this.apply();
    }
  }

  apply() {
    const normal = this.axis === 'y'
      ? new THREE.Vector3(0, -1, 0)
      : (this.axis === 'z' ? new THREE.Vector3(0, 0, -1)
                          : new THREE.Vector3(-1, 0, 0));
    const point = new THREE.Vector3(
      this.axis === 'x' ? this.position : 0,
      this.axis === 'y' ? this.position : 0,
      this.axis === 'z' ? this.position : 0
    );
    this.plane.setFromNormalAndCoplanarPoint(normal, point);
    this.stage.renderer.clippingPlanes = this.enabled ? [this.plane] : [];
  }
}

/* ------------------------------------------------------------------ */
/* selection                                                           */
/* ------------------------------------------------------------------ */

const HIGHLIGHT = new THREE.Color(0x00d4ff);

/**
 * Picking, and the highlight that says what is picked.
 */
export class Selection {
  constructor(stage, assembly) {
    this.stage = stage;
    this.assembly = assembly;
    this.raycaster = new THREE.Raycaster();
    this.pointer = new THREE.Vector2();
    this.selected = null;
    this.onSelect = null;
  }

  /** The part a mesh belongs to, found by walking up the tree. */
  ownerOf(object) {
    let node = object;
    while (node) {
      if (node.userData && node.userData.jarvisId) {
        return node.userData.jarvisId;
      }
      node = node.parent;
    }
    return null;
  }

  /** Pick at a point in normalised device coordinates. */
  pick(x, y) {
    this.pointer.set(x, y);
    this.raycaster.setFromCamera(this.pointer, this.stage.camera);
    const hits = this.raycaster.intersectObject(this.assembly.root, true);
    for (let i = 0; i < hits.length; i++) {
      const id = this.ownerOf(hits[i].object);
      if (id) { return { id: id, point: hits[i].point }; }
    }
    return null;
  }

  select(id) {
    this.clear();
    const record = this.assembly.part(id);
    if (!record) { return null; }
    this.selected = record.id;
    const materials = this.assembly.ownMaterials(record);
    for (let i = 0; i < materials.length; i++) {
      const m = materials[i];
      if (!m.emissive) { continue; }
      m.userData.jarvisBaseEmissive = m.emissive.getHex();
      m.emissive.copy(HIGHLIGHT);
      m.emissiveIntensity = 0.7;
    }
    if (this.onSelect) { this.onSelect(record.id, record); }
    return record;
  }

  clear() {
    if (!this.selected) { return; }
    const record = this.assembly.part(this.selected);
    this.selected = null;
    if (!record || !record.ownedMaterials) { return; }
    for (let i = 0; i < record.ownedMaterials.length; i++) {
      const m = record.ownedMaterials[i];
      if (m.userData.jarvisBaseEmissive === undefined) { continue; }
      m.emissive.setHex(m.userData.jarvisBaseEmissive);
      m.emissiveIntensity = 1;
    }
  }
}

/* ------------------------------------------------------------------ */
/* labels                                                              */
/* ------------------------------------------------------------------ */

function textSprite(text, options) {
  const o = options || {};
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  const font = '600 28px ui-monospace, Menlo, Consolas, monospace';
  ctx.font = font;
  const textWidth = Math.ceil(ctx.measureText(String(text)).width);
  canvas.width = Math.max(48, textWidth + 30);
  canvas.height = 46;
  const c = canvas.getContext('2d');
  c.font = font;
  c.textBaseline = 'middle';
  c.fillStyle = o.fill || 'rgba(1, 13, 20, 0.86)';
  c.strokeStyle = o.stroke || '#00d4ff';
  c.lineWidth = 2;
  const x = 1, y = 1, w = canvas.width - 2, h = canvas.height - 2, r = 9;
  c.beginPath();
  if (c.roundRect) {
    c.roundRect(x, y, w, h, r);
  } else {
    c.moveTo(x + r, y);
    c.arcTo(x + w, y, x + w, y + h, r);
    c.arcTo(x + w, y + h, x, y + h, r);
    c.arcTo(x, y + h, x, y, r);
    c.arcTo(x, y, x + w, y, r);
    c.closePath();
  }
  c.fill();
  c.stroke();
  c.fillStyle = o.text || '#8ffcff';
  c.fillText(String(text), 15, canvas.height / 2 + 1);
  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
    map: texture, transparent: true, depthTest: false, depthWrite: false
  }));
  sprite.scale.set(canvas.width / 220, canvas.height / 220, 1);
  sprite.renderOrder = 10;
  return sprite;
}

/**
 * Labels that follow their parts.
 */
export class Labels {
  constructor(stage, assembly) {
    this.stage = stage;
    this.assembly = assembly;
    this.group = new THREE.Group();
    this.sprites = new Map();
    this.visible = true;
    this.offset = 0.18;
  }

  add(id, text, offset) {
    const record = this.assembly.part(id);
    if (!record) { return null; }
    const sprite = textSprite(text || record.name);
    this.group.add(sprite);
    this.sprites.set(String(id), {
      sprite: sprite,
      offset: offset === undefined ? [0, this.offset, 0] : offset
    });
    return sprite;
  }

  setText(id, text) {
    const entry = this.sprites.get(String(id));
    if (!entry) { return; }
    const old = entry.sprite;
    const replacement = textSprite(text);
    this.group.remove(old);
    if (old.material.map) { old.material.map.dispose(); }
    old.material.dispose();
    entry.sprite = replacement;
    this.group.add(replacement);
  }

  setVisible(on) {
    this.visible = on !== false;
    this.group.visible = this.visible;
  }

  update() {
    const self = this;
    const items = [];
    this.sprites.forEach(function (entry, id) {
      const record = self.assembly.part(id);
      if (!record || !record.visible) {
        entry.sprite.visible = false;
        return;
      }
      entry.sprite.visible = true;
      const box = new THREE.Box3().setFromObject(record.object);
      const centre = box.getCenter(new THREE.Vector3());
      items.push({
        entry: entry,
        position: new THREE.Vector3(
          centre.x + entry.offset[0],
          box.max.y + entry.offset[1],
          centre.z + entry.offset[2]
        )
      });
    });
    if (!items.length) { return; }

    /* Two labels on parts next to each other land on top of one another.
       Measure them on screen and lift the lower one until it clears. */
    const camera = this.stage.camera;
    const target = this.stage.controls.target;
    const distance = camera.position.distanceTo(target);
    const worldHeight = 2 * distance
      * Math.tan((camera.fov * Math.PI / 180) / 2);
    const GAP = 0.11;
    const WIDE = 0.40;

    const placed = items.map(function (item) {
      const ndc = item.position.clone().project(camera);
      return { item: item, ndc: ndc, base: ndc.y };
    });
    placed.sort(function (a, b) { return b.base - a.base; });
    for (let i = 1; i < placed.length; i++) {
      const previous = placed[i - 1];
      const current = placed[i];
      const across = Math.abs(current.ndc.x - previous.ndc.x);
      const below = previous.ndc.y - current.ndc.y;
      if (across < WIDE && below < GAP) {
        const lift = (GAP - below) * (worldHeight / 2);
        current.item.position.y += lift;
        current.ndc.y = previous.ndc.y + GAP;
      }
    }
    items.forEach(function (item) {
      item.entry.sprite.position.copy(item.position);
    });
  }
}

/* ------------------------------------------------------------------ */
/* measurement                                                         */
/* ------------------------------------------------------------------ */

/**
 * Dimension lines between two points, with the distance written on them.
 */
export class Measure {
  constructor(stage) {
    this.stage = stage;
    this.group = new THREE.Group();
    this.group.visible = false;
    this.entries = [];
  }

  setVisible(on) {
    this.group.visible = on !== false;
  }

  add(from, to, text) {
    const a = new THREE.Vector3(from[0], from[1], from[2]);
    const b = new THREE.Vector3(to[0], to[1], to[2]);
    const geometry = new THREE.BufferGeometry().setFromPoints([a, b]);
    const line = new THREE.Line(geometry, new THREE.LineBasicMaterial({
      color: 0xffcc00, depthTest: false
    }));
    line.renderOrder = 11;
    this.group.add(line);
    const distance = a.distanceTo(b);
    const sprite = textSprite(text || (distance.toFixed(3) + ' m'), {
      stroke: '#ffcc00', text: '#ffcc00'
    });
    sprite.position.copy(a).add(b).multiplyScalar(0.5);
    sprite.renderOrder = 12;
    this.group.add(sprite);
    this.entries.push({ line: line, sprite: sprite });
    return { distance: distance };
  }

  clear() {
    this.entries.forEach(function (entry) {
      entry.line.geometry.dispose();
      entry.line.material.dispose();
      if (entry.sprite.material.map) { entry.sprite.material.map.dispose(); }
      entry.sprite.material.dispose();
    });
    this.entries = [];
    this.group.clear();
  }
}

/* ------------------------------------------------------------------ */
/* the workbench                                                       */
/* ------------------------------------------------------------------ */

const STANDARD_COMMANDS = [
  'rotate', 'orbit', 'zoom', 'resetCamera', 'focus', 'isolate', 'showAll',
  'setOpacity', 'highlight', 'setLabel', 'setLabels', 'setParam', 'setParams',
  'step', 'play', 'pause', 'toggleField', 'setCamera', 'compare',
  'explode', 'section', 'select', 'quality', 'measure', 'setVisible', 'reset'
];

/**
 * Everything a scene needs: the stage, the assembly, the controls, and the
 * commands.
 */
export class Workbench {
  constructor(canvas, options) {
    const o = options || {};
    this.stage = new Stage(canvas, o);
    this.assembly = new Assembly(o.name || 'assembly');
    this.stage.scene.add(this.assembly.root);
    this.exploded = new ExplodedView(this.assembly);
    this.section = new SectionView(this.stage);
    this.selection = new Selection(this.stage, this.assembly);
    this.labels = new Labels(this.stage, this.assembly);
    this.measure = new Measure(this.stage);
    this.stage.scene.add(this.labels.group);
    this.stage.scene.add(this.measure.group);

    this.params = {};
    this.telemetry = [];
    this.status = '';
    this.playing = true;
    this.speed = 1;
    this.time = 0;
    this.commands = {};
    this.onState = null;
    this._publishIn = 0;
    this._rootSpin = 0;

    this.stage.onFrame(this._frame.bind(this), true);
  }

  _frame(dt) {
    if (this.playing) { this.time += dt * this.speed; }
    if (this._rootSpin) {
      this.assembly.root.rotation.y += this._rootSpin * dt;
    }
    this.exploded.update(dt);
    this.section.update(dt);
    this.labels.update();
    this._publishIn -= dt;
    if (this._publishIn <= 0) {
      this._publishIn = 0.2;
      this.publish();
    }
  }

  publish() {
    if (this.onState) { this.onState(this.state()); }
  }

  /** Everything the HUD should know about right now. */
  state() {
    const metrics = this.stage.metrics();
    const telemetry = [];
    for (let i = 0; i < this.telemetry.length; i++) {
      const item = this.telemetry[i];
      telemetry.push({
        name: item.name,
        value: item.value,
        unit: item.unit || '',
        kind: item.kind || 'derived'
      });
    }
    telemetry.push({ name: 'FPS', value: metrics.fps, unit: 'fps',
                     kind: 'measured' });
    telemetry.push({ name: 'Draw calls', value: metrics.drawCalls,
                     unit: '', kind: 'measured' });
    telemetry.push({ name: 'Triangles', value: metrics.triangles,
                     unit: '', kind: 'measured' });
    return {
      scene: this.assembly.scene(),
      telemetry: telemetry,
      params: Object.assign({}, this.params),
      status: this.status,
      hierarchy: this.assembly.hierarchy(),
      metrics: metrics,
      quality: this.stage.quality,
      explode: this.exploded.target,
      playing: this.playing,
      section: { enabled: this.section.enabled, axis: this.section.axis },
      selection: this.selection.selected
    };
  }

  /** Put the camera where the assembly reads best. */
  frame(options) { return this.stage.frame(this.assembly.root, options); }

  /** Register a command of your own. */
  register(name, fn) { this.commands[String(name)] = fn; }

  /** Set the root assembly turning, in radians a second. */
  spin(radiansPerSecond) { this._rootSpin = Number(radiansPerSecond) || 0; }

  _visibleOnly(id, visible) {
    const record = this.assembly.part(id);
    if (!record) { return false; }
    /* Always a yes or a no. A part that is hidden must say so in the
       state, or the HUD would go on showing it as there. */
    const show = visible !== false && visible !== undefined;
    record.visible = show;
    record.object.visible = show;
    return true;
  }

  /** Run one of the standard commands. */
  handle(name, args) {
    const a = args || {};
    const self = this;
    try {
      switch (name) {
        case 'rotate': {
          const axis = a.axis || 'y';
          const delta = Number(a.delta !== undefined ? a.delta : a.value) || 0;
          const part = a.id ? this.assembly.part(a.id) : null;
          const target = part ? part.object : this.assembly.root;
          const radians = delta * Math.PI / 180;
          if (axis === 'x') { target.rotation.x += radians; }
          else if (axis === 'z') { target.rotation.z += radians; }
          else { target.rotation.y += radians; }
          return true;
        }
        case 'orbit': {
          const yaw = Number(a.yaw) || 0;
          const pitch = Number(a.pitch) || 0;
          const offset = this.stage.camera.position.clone()
            .sub(this.stage.controls.target);
          const radius = offset.length();
          const theta = Math.atan2(offset.x, offset.z) + yaw * Math.PI / 180;
          const phi = Math.acos(clamp(offset.y / Math.max(radius, 1e-6), -1, 1))
            + pitch * Math.PI / 180;
          const sinPhi = Math.sin(phi);
          this.stage.camera.position.set(
            this.stage.controls.target.x + radius * sinPhi * Math.sin(theta),
            this.stage.controls.target.y + radius * Math.cos(phi),
            this.stage.controls.target.z + radius * sinPhi * Math.cos(theta)
          );
          this.stage.controls.update();
          return true;
        }
        case 'zoom': {
          const delta = Number(a.delta !== undefined ? a.delta : a.value) || 0;
          const offset = this.stage.camera.position.clone()
            .sub(this.stage.controls.target);
          const factor = clamp(1 - delta / 200, 0.2, 5);
          offset.setLength(Math.max(0.05, offset.length() * factor));
          this.stage.camera.position.copy(this.stage.controls.target).add(offset);
          this.stage.controls.update();
          return true;
        }
        case 'resetCamera':
        case 'reset':
          this.stage.frame(this.assembly.root);
          this.exploded.setFactor(0);
          this.section.setEnabled(false);
          this.selection.clear();
          return true;
        case 'focus': {
          const record = this.assembly.part(a.id);
          if (!record) { return false; }
          this.stage.frame(record.object, { distance: 1.9 });
          return true;
        }
        case 'isolate': {
          const target = a.id ? String(a.id) : null;
          if (!target) { return false; }
          const family = this.assembly.descendants(target);
          const inFamily = {};
          family.forEach(function (r) { inFamily[r.id] = true; });
          let found = false;
          this.assembly.records().forEach(function (r) {
            const show = !!inFamily[r.id];
            if (show) { found = true; }
            self._visibleOnly(r.id, show);
          });
          return found;
        }
        case 'showAll': {
          this.assembly.records().forEach(function (r) {
            self._visibleOnly(r.id, true);
          });
          return true;
        }
        case 'setVisible': {
          return this._visibleOnly(a.id, a.visible !== false);
        }
        case 'setOpacity': {
          const record = this.assembly.part(a.id);
          if (!record) { return false; }
          const value = clamp(Number(a.value), 0, 1);
          record.opacity = value;
          const materials = this.assembly.ownMaterials(record);
          for (let i = 0; i < materials.length; i++) {
            materials[i].opacity = value;
            materials[i].transparent = value < 0.999;
            materials[i].depthWrite = value > 0.5;
          }
          return true;
        }
        case 'highlight': {
          if (a.on === false) { this.selection.clear(); return true; }
          return this.selection.select(a.id) !== null;
        }
        case 'select': {
          if (!a.id) { this.selection.clear(); return true; }
          return this.selection.select(a.id) !== null;
        }
        case 'setLabel': {
          const record = this.assembly.part(a.id);
          if (!record) { return false; }
          record.label = a.text;
          if (this.labels.sprites.has(record.id)) {
            this.labels.setText(record.id, a.text);
          } else {
            this.labels.add(record.id, a.text);
          }
          return true;
        }
        case 'setLabels': {
          this.labels.setVisible(a.visible !== false);
          return true;
        }
        case 'setParam': {
          this.params[a.name] = a.value;
          return true;
        }
        case 'setParams': {
          const values = a.values || {};
          Object.keys(values).forEach(function (key) {
            self.params[key] = values[key];
          });
          return true;
        }
        case 'step': {
          const dt = Number(a.dt) || 0.016;
          this.time += dt;
          /* One step by hand, even when the scene is paused. */
          this.stage.runHooks(dt);
          return true;
        }
        case 'play': {
          this.playing = true;
          this.stage.paused = false;
          return true;
        }
        case 'pause': {
          this.playing = false;
          this.stage.paused = true;
          return true;
        }
        case 'explode': {
          const amount = a.factor !== undefined ? a.factor
            : (a.value !== undefined ? a.value : 0.5);
          this.exploded.setFactor(amount);
          return true;
        }
        case 'section': {
          this.section.setEnabled(a.on !== false, a.axis, a.position);
          return true;
        }
        case 'quality': {
          const name = this.stage.setQuality(a.preset || a.quality || 'medium');
          this.stage.options.quality = name;
          return name;
        }
        case 'measure': {
          if (a.on === false) { this.measure.setVisible(false); return true; }
          this.measure.setVisible(true);
          if (a.from && a.to) { this.measure.add(a.from, a.to, a.text); }
          return true;
        }
        case 'setCamera': {
          if (a.position) {
            this.stage.camera.position.set(a.position[0], a.position[1],
                                           a.position[2]);
          }
          if (a.target) {
            this.stage.controls.target.set(a.target[0], a.target[1],
                                           a.target[2]);
          }
          this.stage.controls.update();
          return true;
        }
        case 'toggleField': {
          if (this.commands.toggleField) {
            return this.commands.toggleField(a);
          }
          return false;
        }
        case 'compare': {
          if (this.commands.compare) { return this.commands.compare(a); }
          return false;
        }
        default:
          if (this.commands[name]) { return this.commands[name](a); }
          return false;
      }
    } catch (err) {
      console.error('command ' + name + ' failed', err);
      return false;
    }
  }

  /** Bind every standard command to the bridge, so a page need not. */
  bind(bridge) {
    const self = this;
    STANDARD_COMMANDS.forEach(function (name) {
      bridge.on(name, function (args) { return self.handle(name, args); });
    });
    return this;
  }

  start() {
    this.stage.start();
    this.publish();
    return this;
  }

  dispose() {
    this.measure.clear();
    this.stage.dispose();
  }
}

/**
 * Wire a workbench to the page bridge and start it.
 *
 * The page then only has to build an assembly and say what the machine
 * does; the commands, the lighting, the framing and the reporting are
 * already handled.
 */
export function boot(canvas, options, bridge) {
  const bench = new Workbench(canvas, options);
  bench.bind(bridge);
  bench.start();
  return bench;
}

export { crankSlider, rpmToRadians, material, roughnessTexture };
