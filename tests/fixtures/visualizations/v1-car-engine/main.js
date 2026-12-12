import * as THREE from "three";
import { OrbitControls } from "/vendor/OrbitControls.js";

const canvas = document.querySelector("#visualization");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x111111);

const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1000);
camera.position.set(0, 1.5, 6);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

// Scene Lighting
const ambientLight = new THREE.AmbientLight(0xffffff, 0.7);
scene.add(ambientLight);
const directionalLight = new THREE.DirectionalLight(0xffffff, 1.2);
directionalLight.position.set(5, 10, 7);
scene.add(directionalLight);

// Engine Materials
const matBlock = new THREE.MeshStandardMaterial({ color: 0x555555, metallic: 0.6, roughness: 0.7 });
const matPiston = new THREE.MeshStandardMaterial({ color: 0xAAAAAA, metallic: 0.9, roughness: 0.3 });
const matCrank = new THREE.MeshStandardMaterial({ color: 0x333333, metallic: 1, roughness: 0.2 });
const matFlame = new THREE.MeshBasicMaterial({ color: 0xFF4500, transparent: true, opacity: 0 });

// Main Engine Group
const engineGroup = new THREE.Group();
scene.add(engineGroup);

// Engine Block (simplified box)
const blockGeo = new THREE.BoxGeometry(4, 2, 1.5);
const block = new THREE.Mesh(blockGeo, matBlock);
block.position.y = 0.5;
block.name = "Block";
engineGroup.add(block);

// Crankshaft Group
const crankshaftGroup = new THREE.Group();
engineGroup.add(crankshaftGroup);
const crankGeo = new THREE.CylinderGeometry(0.1, 0.1, 4, 16);
crankGeo.rotateZ(Math.PI / 2);
const crankMain = new THREE.Mesh(crankGeo, matCrank);
crankshaftGroup.add(crankMain);

// Pistons and Connecting Rods
const pistonGroup = new THREE.Group();
engineGroup.add(pistonGroup);

const pistonGeo = new THREE.CylinderGeometry(0.3, 0.3, 0.5, 32);
const rodGeo = new THREE.CylinderGeometry(0.05, 0.05, 1.8, 8);
const combustionGeo = new THREE.CylinderGeometry(0.31, 0.31, 0.2, 32, 1, true);

const pistons = [];
const rods = [];
const flames = [];

for (let i = 0; i < 4; i++) {
  const p = new THREE.Mesh(pistonGeo, matPiston);
  const r = new THREE.Mesh(rodGeo, matCrank);
  const f = new THREE.Mesh(combustionGeo, matFlame);
  
  p.position.x = -1.5 + i;
  f.position.x = -1.5 + i;
  
  pistonGroup.add(p);
  pistonGroup.add(f);
  crankshaftGroup.add(r); // Rods attached to crank for visualization simplification
  
  pistons.push(p);
  rods.push(r);
  flames.push(f);
}

// Interaction State
const state = {
  rpm: 0,
  params: { throttle: 0.1 },
  running: true
};

const parts = {
  block, crankshaft: crankshaftGroup, pistons: pistonGroup
};

// Jarvis Integration
if (window.jarvis) {
  jarvis.on("setParam", ({ name, value }) => {
    if (name === "throttle") {
      state.params.throttle = value;
      jarvis.set({ params: state.params });
    }
  });

  jarvis.on("pause", () => { state.running = false; jarvis.set({status: "Paused"}); });
  jarvis.on("play", () => { state.running = true; jarvis.set({status: "Running"}); });

  jarvis.on("isolate", ({ id }) => {
    Object.keys(parts).forEach(key => {
      parts[key].visible = (key === id);
    });
    jarvis.set({ scene: describeScene() });
  });

  jarvis.on("showAll", () => {
    Object.keys(parts).forEach(key => parts[key].visible = true);
    jarvis.set({ scene: describeScene() });
  });

  jarvis.on("setOpacity", ({id, value}) => {
    // Simplification: adjust block opacity if specified
    if(id === 'block' && block.material) {
       block.material.transparent = true;
       block.material.opacity = value;
       jarvis.set({ scene: describeScene() });
    }
  });
}

function describeScene() {
  return [
    { id: "block", name: "Engine Block", kind: "static", visible: block.visible, opacity: matBlock.opacity || 1 },
    { id: "crankshaft", name: "Crankshaft", kind: "complex", visible: crankshaftGroup.visible, opacity: 1 },
    { id: "pistons", name: "Piston Assembly", kind: "complex", visible: pistonGroup.visible, opacity: 1 }
  ];
}

function updateTelemetry() {
    if(window.jarvis) {
        jarvis.set({
            telemetry: [
                { name: "Engine RPM", value: Math.round(state.rpm), unit: "RPM" },
                { name: "Throttle", value: Math.round(state.params.throttle * 100), unit: "%" }
            ]
        });
    }
}

// Camera tracking state
let lastCamPos = new THREE.Vector3();
let lastControlsTarget = new THREE.Vector3();

function publishCamera() {
    if (!window.jarvis) return;
    if (!lastCamPos.equals(camera.position) || !lastControlsTarget.equals(controls.target)) {
        lastCamPos.copy(camera.position);
        lastControlsTarget.copy(controls.target);
        jarvis.set({
            camera: {
                position: [camera.position.x, camera.position.y, camera.position.z],
                target: [controls.target.x, controls.target.y, controls.target.z]
            }
        });
    }
}

// Resize Handling
function resize() {
  renderer.setSize(window.innerWidth, window.innerHeight);
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
}
window.addEventListener("resize", resize);
resize();

// Animation Loop
const clock = new THREE.Clock();
let teleTimer = 0;

function animate() {
  requestAnimationFrame(animate);
  const dt = clock.getDelta();
  const time = clock.getElapsedTime();

  if (state.running) {
    const targetRPM = state.params.throttle * 6000;
    state.rpm = THREE.MathUtils.lerp(state.rpm, targetRPM, dt * 1.5);
    
    const angle = (state.rpm / 60) * Math.PI * 2 * time;
    crankshaftGroup.rotation.x = angle;
    
    // Piston motion (simplified animation offsets)
    const offsets = [0, Math.PI, Math.PI, 0]; // Standard firing order approximation
    for (let i = 0; i < 4; i++) {
        const pistonAngle = angle + offsets[i];
        const pistonY = Math.sin(pistonAngle) * 0.7 + 1.2;
        pistons[i].position.y = pistonY;
        flames[i].position.y = pistonY + 0.3;

        // Flame flash near top dead center
        const flamePhase = Math.cos(pistonAngle);
        flames[i].material.opacity = Math.max(0, flamePhase * flamePhase * (state.params.throttle > 0.1 ? 1 : 0) - 0.7) * 2;
        
        // Rod connection visual
        rods[i].position.set(-1.5 + i, Math.sin(pistonAngle) * 0.35, Math.cos(pistonAngle) * 0.35);
        rods[i].rotation.x = -pistonAngle;
    }
  }

  controls.update();
  publishCamera();

  teleTimer += dt;
  if(teleTimer > 0.5) {
      updateTelemetry();
      teleTimer = 0;
  }

  renderer.render(scene, camera);
}

// Init Jarvis
if(window.jarvis) {
    jarvis.set({
        scene: describeScene(),
        params: state.params,
        status: "Engine Idle"
    });
    updateTelemetry();
    jarvis.ready();
}

animate();