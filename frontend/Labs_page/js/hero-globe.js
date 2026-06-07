import * as THREE from 'three';
import * as BufferGeometryUtils from 'three/addons/utils/BufferGeometryUtils.js';

const VERTEX_SHADER = `
attribute float size;
attribute vec3 ca;
varying vec3 vColor;

void main() {
  vColor = ca;
  vec4 mvPosition = modelViewMatrix * vec4(position, 1.0);
  gl_PointSize = size * (320.0 / -mvPosition.z);
  gl_Position = projectionMatrix * mvPosition;
}
`;

const FRAGMENT_SHADER = `
uniform vec3 color;
uniform float opacity;
uniform sampler2D pointTexture;
varying vec3 vColor;

void main() {
  vec4 tex = texture2D(pointTexture, gl_PointCoord);
  vec3 rgb = color * vColor * tex.rgb;
  float alpha = tex.a * opacity;
  if (alpha < 0.03) discard;
  gl_FragColor = vec4(rgb, alpha);
}
`;

function createDiscTexture() {
  const size = 32;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  const gradient = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  gradient.addColorStop(0, 'rgba(255, 255, 255, 1)');
  gradient.addColorStop(0.55, 'rgba(255, 255, 255, 0.85)');
  gradient.addColorStop(1, 'rgba(255, 255, 255, 0)');
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, size, size);
  return new THREE.CanvasTexture(canvas);
}

function sortPoints(sphere, camera) {
  const vector = new THREE.Vector3();
  const matrix = new THREE.Matrix4();
  matrix.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
  matrix.multiply(sphere.matrixWorld);

  const geometry = sphere.geometry;
  let index = geometry.getIndex();
  const positions = geometry.getAttribute('position').array;
  const length = positions.length / 3;

  if (index === null) {
    const array = new Uint16Array(length);
    for (let i = 0; i < length; i++) array[i] = i;
    index = new THREE.BufferAttribute(array, 1);
    geometry.setIndex(index);
  }

  const sortArray = new Array(length);
  for (let i = 0; i < length; i++) {
    vector.fromArray(positions, i * 3);
    vector.applyMatrix4(matrix);
    sortArray[i] = [vector.z, i];
  }

  sortArray.sort((a, b) => b[0] - a[0]);

  const indices = index.array;
  for (let i = 0; i < length; i++) indices[i] = sortArray[i][1];
  geometry.index.needsUpdate = true;
}

function init() {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

  const container = document.getElementById('bg-canvas');
  if (!container) return;

  const baseRadius = 100;
  let width = window.innerWidth;
  let height = window.innerHeight;

  const camera = new THREE.PerspectiveCamera(42, width / height, 1, 2000);
  camera.position.z = 320;

  const scene = new THREE.Scene();

  let sphereGeometry = new THREE.SphereGeometry(baseRadius, 24, 14);
  sphereGeometry.deleteAttribute('normal');
  sphereGeometry.deleteAttribute('uv');
  sphereGeometry = BufferGeometryUtils.mergeVertices(sphereGeometry);

  const positionAttribute = sphereGeometry.getAttribute('position');
  const pointCount = positionAttribute.count;
  const colors = new Float32Array(pointCount * 3);
  const sizes = new Float32Array(pointCount);
  const color = new THREE.Color();
  const vertex = new THREE.Vector3();

  for (let i = 0; i < pointCount; i++) {
    vertex.fromBufferAttribute(positionAttribute, i);
    const t = i / pointCount;
    const lightness = 0.38 + ((vertex.y + baseRadius) / (6 * baseRadius)) * 0.34;
    color.setHSL(0, 0, lightness);
    color.toArray(colors, i * 3);
    sizes[i] = 9 + 5 * (0.5 + 0.5 * Math.sin(t * Math.PI * 3));
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', positionAttribute);
  geometry.setAttribute('size', new THREE.BufferAttribute(sizes, 1));
  geometry.setAttribute('ca', new THREE.BufferAttribute(colors, 3));
  const colorAttr = geometry.getAttribute('ca');

  const material = new THREE.ShaderMaterial({
    uniforms: {
      color: { value: new THREE.Color(0x7a7a7a) },
      opacity: { value: 0.36 },
      pointTexture: { value: createDiscTexture() }
    },
    vertexShader: VERTEX_SHADER,
    fragmentShader: FRAGMENT_SHADER,
    transparent: true,
    depthWrite: false,
    blending: THREE.NormalBlending
  });

  const sphere = new THREE.Points(geometry, material);
  scene.add(sphere);

  const renderer = new THREE.WebGLRenderer({
    alpha: true,
    antialias: false,
    powerPreference: 'low-power'
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.25));
  renderer.setSize(width, height);
  renderer.setClearColor(0x000000, 0);
  container.appendChild(renderer.domElement);

  function updateScale() {
    width = window.innerWidth;
    height = window.innerHeight;
    const targetDiameterPx = Math.min(width * 0.92, 1100);
    const vFov = (camera.fov * Math.PI) / 180;
    const visibleHeight = 2 * Math.tan(vFov / 2) * camera.position.z;
    const visibleWidth = visibleHeight * (width / height);
    const worldPerPixel = visibleWidth / width;
    const scale = (targetDiameterPx * worldPerPixel) / (baseRadius * 2);
    sphere.scale.setScalar(scale);
  }

  function onResize() {
    width = window.innerWidth;
    height = window.innerHeight;
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height);
    updateScale();
  }

  window.addEventListener('resize', onResize);
  updateScale();

  let frame = 0;
  const sizeAttr = geometry.attributes.size;

  function render() {
    frame += 1;
    const time = Date.now() * 0.003;

    sphere.rotation.y = 0.014 * time;
    sphere.rotation.z = 0.008 * time;

    if (frame % 4 === 0) {
      for (let i = 0; i < pointCount; i++) {
        sizes[i] = 9 + 5 * Math.sin(0.1 * i + time);
      }
      sizeAttr.needsUpdate = true;
    }

    if (frame % 6 === 0) sortPoints(sphere, camera);

    renderer.render(scene, camera);
  }

  function applyTheme(theme) {
    const isDark = theme === 'dark';
    material.uniforms.color.value.setHex(isDark ? 0xd8d8d8 : 0x7a7a7a);
    material.uniforms.opacity.value = isDark ? 0.38 : 0.36;

    for (let i = 0; i < pointCount; i++) {
      vertex.fromBufferAttribute(positionAttribute, i);
      const lightness = isDark
        ? 0.62 + ((vertex.y + baseRadius) / (6 * baseRadius)) * 0.2
        : 0.38 + ((vertex.y + baseRadius) / (6 * baseRadius)) * 0.34;
      color.setHSL(0, 0, lightness);
      color.toArray(colors, i * 3);
    }
    colorAttr.needsUpdate = true;
  }

  window.addEventListener('themechange', (event) => {
    applyTheme(event.detail.theme);
  });

  applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');

  renderer.setAnimationLoop(render);
}

init();
