import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { OBJLoader } from 'three/addons/loaders/OBJLoader.js';
const MODEL_BASE = 'assets/models/obj';

function combineBuffer(model, bufferName) {
  let count = 0;
  model.traverse((child) => {
    if (child.isMesh) count += child.geometry.attributes[bufferName].array.length;
  });

  const combined = new Float32Array(count);
  let offset = 0;
  model.traverse((child) => {
    if (child.isMesh) {
      const buffer = child.geometry.attributes[bufferName];
      combined.set(buffer.array, offset);
      offset += buffer.array.length;
    }
  });

  return new THREE.BufferAttribute(combined, 3);
}

function createMesh(positions, parent, meshes, clonemeshes, humanMaterials, scale, x, y, z, color) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', positions.clone());
  geometry.setAttribute('initialPosition', positions.clone());
  geometry.attributes.position.setUsage(THREE.DynamicDrawUsage);

  const material = new THREE.PointsMaterial({ size: 30, color, transparent: true, opacity: 0.95 });
  humanMaterials.push(material);

  const mesh = new THREE.Points(geometry, material);
  mesh.scale.setScalar(scale);
  mesh.position.set(x, y, z);
  parent.add(mesh);
  clonemeshes.push({ mesh, speed: 0.5 + Math.random() });

  meshes.push({
    mesh,
    verticesDown: 0,
    verticesUp: 0,
    direction: 0,
    speed: 15,
    delay: Math.floor(200 + 200 * Math.random()),
    start: Math.floor(100 + 200 * Math.random())
  });
}

function stepMeshes(_meshes, clonemeshes, parent, delta, autoRotate) {
  if (autoRotate) parent.rotation.y += -0.02 * delta;

  for (let j = 0; j < clonemeshes.length; j++) {
    clonemeshes[j].mesh.rotation.y += -0.1 * delta * clonemeshes[j].speed;
  }
}

function init() {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

  const container = document.getElementById('humans-canvas');
  if (!container) return;

  let width = container.clientWidth;
  let height = container.clientHeight;
  if (!width || !height) return;

  const camera = new THREE.PerspectiveCamera(20, width / height, 1, 50000);
  camera.position.set(0, 700, 7000);
  camera.lookAt(0, 0, 0);

  const scene = new THREE.Scene();
  const sceneBg = new THREE.Color(0xf7f6f3);
  scene.background = sceneBg;
  scene.fog = new THREE.FogExp2(0xf7f6f3, 0.0000675);

  const parent = new THREE.Object3D();
  scene.add(parent);

  const gridPlane = new THREE.PlaneGeometry(15000, 15000, 40, 40);
  const gridMaterial = new THREE.PointsMaterial({ color: 0x9a9a9a, size: 11, transparent: true, opacity: 0.75 });
  const gridPoints = new THREE.Points(gridPlane, gridMaterial);
  gridPoints.position.y = -400;
  gridPoints.rotation.x = -Math.PI / 2;
  parent.add(gridPoints);

  const gridLineMaterial = new THREE.LineBasicMaterial({ color: 0xb0b0b0, transparent: true, opacity: 0.45 });
  const gridLines = new THREE.LineSegments(new THREE.EdgesGeometry(gridPlane), gridLineMaterial);
  gridLines.position.y = -400;
  gridLines.rotation.x = -Math.PI / 2;
  parent.add(gridLines);

  const meshes = [];
  const clonemeshes = [];
  const humanMaterials = [];
  const loader = new OBJLoader();

  loader.load(`${MODEL_BASE}/male02/male02.obj`, (object) => {
    const positions = combineBuffer(object, 'position');
    createMesh(positions, parent, meshes, clonemeshes, humanMaterials, 6.2, -550, -350, 500, 0x4a4a4a);
    createMesh(positions, parent, meshes, clonemeshes, humanMaterials, 6.2, 450, -350, -400, 0x5c5c5c);
  });

  loader.load(`${MODEL_BASE}/female02/female02.obj`, (object) => {
    const positions = combineBuffer(object, 'position');
    createMesh(positions, parent, meshes, clonemeshes, humanMaterials, 6.2, -150, -350, 0, 0x3d3d3d);
    createMesh(positions, parent, meshes, clonemeshes, humanMaterials, 6.2, 650, -350, 350, 0x666666);
  });

  const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'low-power' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1));
  renderer.setSize(width, height);
  container.appendChild(renderer.domElement);

  let userDragging = false;
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.06;
  controls.enablePan = false;
  controls.enableZoom = false;
  controls.minDistance = 7000;
  controls.maxDistance = 7000;
  controls.maxPolarAngle = Math.PI / 2.05;
  controls.target.set(0, -120, 0);
  controls.addEventListener('start', () => { userDragging = true; });
  controls.addEventListener('end', () => { userDragging = false; });

  let running = false;
  let lastTime = performance.now();

  function resize() {
    width = container.clientWidth;
    height = container.clientHeight;
    if (!width || !height) return;
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height);
  }

  const ro = new ResizeObserver(resize);
  ro.observe(container);
  window.addEventListener('resize', resize);

  function animate(now) {
    if (!running) return;
    const delta = Math.min(2, 10 * ((now - lastTime) / 1000));
    lastTime = now;
    controls.update();
    if (meshes.length) stepMeshes(meshes, clonemeshes, parent, delta, !userDragging);
    renderer.render(scene, camera);
    requestAnimationFrame(animate);
  }

  const io = new IntersectionObserver(
    (entries) => {
      running = entries.some((e) => e.isIntersecting);
      if (running) {
        lastTime = performance.now();
        requestAnimationFrame(animate);
      }
    },
    { threshold: 0.05 }
  );
  io.observe(container);

  const humanLightColors = [0xbcbcbc, 0xc8c8c8, 0xb0b0b0, 0xd4d4d4];
  const humanDarkColors = [0x4a4a4a, 0x5c5c5c, 0x3d3d3d, 0x666666];

  function applyTheme(theme) {
    const isDark = theme === 'dark';
    const bg = isDark ? 0x0f0f10 : 0xf7f6f3;
    sceneBg.setHex(bg);
    scene.fog.color.setHex(bg);
    gridMaterial.color.setHex(isDark ? 0x8a8a8a : 0x9a9a9a);
    gridLineMaterial.color.setHex(isDark ? 0x707070 : 0xb0b0b0);
    gridMaterial.opacity = isDark ? 0.65 : 0.75;
    gridLineMaterial.opacity = isDark ? 0.38 : 0.45;

    humanMaterials.forEach((material, index) => {
      const palette = isDark ? humanLightColors : humanDarkColors;
      material.color.setHex(palette[index % palette.length]);
    });
  }

  window.addEventListener('themechange', (event) => {
    applyTheme(event.detail.theme);
  });

  applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');
}

init();
