import * as THREE from 'three';

const VERTEX_SHADER = `
attribute float scale;
void main() {
  vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = scale * (280.0 / -mvPosition.z);
  gl_Position = projectionMatrix * mvPosition;
}
`;

const FRAGMENT_SHADER = `
uniform vec3 color;
uniform float opacity;
void main() {
  float dist = length(gl_PointCoord - vec2(0.5));
  if (dist > 0.46) discard;
  float alpha = smoothstep(0.46, 0.2, dist) * opacity;
  gl_FragColor = vec4(color, alpha);
}
`;

const SEPARATION = 72;
const AMOUNT_X = 42;
const AMOUNT_Y = 42;

function init() {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

  const container = document.getElementById('bg-canvas');
  if (!container) return;

  let width = container.clientWidth;
  let height = container.clientHeight;
  if (!width || !height) return;

  const camera = new THREE.PerspectiveCamera(58, width / height, 1, 8000);
  camera.position.set(0, 320, 720);
  camera.lookAt(0, 0, 0);

  const scene = new THREE.Scene();

  const numParticles = AMOUNT_X * AMOUNT_Y;
  const positions = new Float32Array(numParticles * 3);
  const scales = new Float32Array(numParticles);

  let i = 0;
  let j = 0;
  for (let ix = 0; ix < AMOUNT_X; ix++) {
    for (let iy = 0; iy < AMOUNT_Y; iy++) {
      positions[i] = ix * SEPARATION - (AMOUNT_X * SEPARATION) / 2;
      positions[i + 1] = 0;
      positions[i + 2] = iy * SEPARATION - (AMOUNT_Y * SEPARATION) / 2;
      scales[j] = 1;
      i += 3;
      j += 1;
    }
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute('scale', new THREE.BufferAttribute(scales, 1));

  const material = new THREE.ShaderMaterial({
    uniforms: {
      color: { value: new THREE.Color(0x7a7a7a) },
      opacity: { value: 0.32 }
    },
    vertexShader: VERTEX_SHADER,
    fragmentShader: FRAGMENT_SHADER,
    transparent: true,
    depthWrite: false
  });

  const particles = new THREE.Points(geometry, material);
  particles.rotation.x = -0.42;
  scene.add(particles);

  const renderer = new THREE.WebGLRenderer({
    alpha: true,
    antialias: false,
    powerPreference: 'low-power'
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.25));
  renderer.setSize(width, height);
  renderer.setClearColor(0x000000, 0);
  container.appendChild(renderer.domElement);

  const baseCamera = { x: 0, y: 320, z: 720 };
  let count = 0;
  let running = true;
  let mouseX = 0;
  let mouseY = 0;
  let windowHalfX = window.innerWidth / 2;
  let windowHalfY = window.innerHeight / 2;

  function onPointerMove(event) {
    if (event.isPrimary === false) return;
    mouseX = event.clientX - windowHalfX;
    mouseY = event.clientY - windowHalfY;
  }

  function resize() {
    width = container.clientWidth;
    height = container.clientHeight;
    if (!width || !height) return;
    windowHalfX = window.innerWidth / 2;
    windowHalfY = window.innerHeight / 2;
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height);
  }

  window.addEventListener('pointermove', onPointerMove, { passive: true });

  const ro = new ResizeObserver(resize);
  ro.observe(container);
  window.addEventListener('resize', resize);

  function applyTheme(theme) {
    const isDark = theme === 'dark';
    material.uniforms.color.value.setHex(isDark ? 0xd0d0d0 : 0x7a7a7a);
    material.uniforms.opacity.value = isDark ? 0.28 : 0.3;
  }

  window.addEventListener('themechange', (event) => {
    applyTheme(event.detail.theme);
  });

  applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');

  function render() {
    if (!running) return;

    const pos = geometry.attributes.position.array;
    const sc = geometry.attributes.scale.array;
    let pi = 0;
    let sj = 0;

    for (let ix = 0; ix < AMOUNT_X; ix++) {
      for (let iy = 0; iy < AMOUNT_Y; iy++) {
        pos[pi + 1] =
          Math.sin((ix + count) * 0.28) * 28 +
          Math.sin((iy + count) * 0.42) * 28;
        sc[sj] =
          (Math.sin((ix + count) * 0.28) + 1) * 3.2 +
          (Math.sin((iy + count) * 0.42) + 1) * 3.2 +
          2.5;
        pi += 3;
        sj += 1;
      }
    }

    geometry.attributes.position.needsUpdate = true;
    geometry.attributes.scale.needsUpdate = true;

    const targetX = mouseX * 0.5;
    const targetY = baseCamera.y - mouseY * 0.35;
    camera.position.x += (targetX - camera.position.x) * 0.05;
    camera.position.y += (targetY - camera.position.y) * 0.05;
    camera.position.z = baseCamera.z;
    camera.lookAt(0, 0, 0);

    renderer.render(scene, camera);
    count += 0.045;
  }

  renderer.setAnimationLoop(render);

  document.addEventListener('visibilitychange', () => {
    running = !document.hidden;
    if (running) renderer.setAnimationLoop(render);
    else renderer.setAnimationLoop(null);
  });
}

init();
