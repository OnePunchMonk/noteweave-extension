// Hero duck — glass glTF from the three.js caustics example, tuned for the site palette.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';

(function () {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  if (window.isPerfLite && window.isPerfLite()) return;

  var container = document.getElementById('hero-duck');
  if (!container) return;

  var width = container.clientWidth;
  var height = container.clientHeight;
  if (!width || !height) {
    var waitRo = new ResizeObserver(function () {
      if (container.clientWidth && container.clientHeight) {
        waitRo.disconnect();
        init();
      }
    });
    waitRo.observe(container);
    return;
  }
  init();

  function init() {
    var width = container.clientWidth;
    var height = container.clientHeight;

    var camera = new THREE.PerspectiveCamera(34, width / height, 0.1, 100);
    camera.position.set(0, 0.08, 2.15);

    var scene = new THREE.Scene();

    var ambient = new THREE.AmbientLight(0xffffff, 0.85);
    scene.add(ambient);

    var keyLight = new THREE.DirectionalLight(0xffffff, 1.1);
    keyLight.position.set(2.5, 4, 5);
    scene.add(keyLight);

    var fillLight = new THREE.DirectionalLight(0xfff4c2, 0.55);
    fillLight.position.set(-3, 1, 2);
    scene.add(fillLight);

    var rimLight = new THREE.DirectionalLight(0xfffbeb, 0.4);
    rimLight.position.set(1, 2, -4);
    scene.add(rimLight);

    var duckRoot = new THREE.Group();
    scene.add(duckRoot);

    // classic rubber-duck gold, like the three.js caustics example
    var duckColors = {
      light: 0xffd700,
      dark: 0xffe566
    };

    var duckMaterial = new THREE.MeshPhysicalMaterial({
      color: duckColors.light,
      metalness: 0,
      roughness: 0.1,
      transmission: 0.96,
      thickness: 0.25,
      ior: 1.5,
      transparent: true,
      opacity: 1,
      clearcoat: 0.75,
      clearcoatRoughness: 0.08,
      side: THREE.DoubleSide
    });

    var duckMesh = null;
    var duckUnit = 1;

    function fitDuck() {
      if (!duckMesh) return;
      var vFov = (camera.fov * Math.PI) / 180;
      var dist = camera.position.z;
      var visibleH = 2 * Math.tan(vFov / 2) * dist;
      var visibleW = visibleH * camera.aspect;
      var target = Math.min(visibleW, visibleH) * 0.9;
      duckMesh.scale.setScalar(target / duckUnit);
    }

    function applyTheme(theme) {
      var isDark = theme === 'dark';
      var hex = isDark ? duckColors.dark : duckColors.light;
      duckMaterial.color.setHex(hex);
      fillLight.color.setHex(isDark ? 0xfde68a : 0xfff4c2);
      rimLight.color.setHex(isDark ? 0xfff9db : 0xfffbeb);
      keyLight.intensity = isDark ? 1.25 : 1.1;
    }

    var dracoLoader = new DRACOLoader();
    dracoLoader.setDecoderPath('https://cdn.jsdelivr.net/npm/three@0.170.0/examples/jsm/libs/draco/gltf/');

    new GLTFLoader()
      .setDRACOLoader(dracoLoader)
      .load(
        'assets/models/duck.glb',
        function (gltf) {
          duckMesh = gltf.scene;
          duckMesh.traverse(function (child) {
            if (!child.isMesh) return;
            child.material = duckMaterial;
          });

          var bounds = new THREE.Box3().setFromObject(duckMesh);
          var size = bounds.getSize(new THREE.Vector3());
          duckUnit = Math.max(size.x, size.y, size.z) || 1;
          duckMesh.scale.setScalar(1 / duckUnit);

          bounds.setFromObject(duckMesh);
          var center = bounds.getCenter(new THREE.Vector3());
          duckMesh.position.sub(center);

          duckRoot.add(duckMesh);
          fitDuck();
          applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');
        },
        undefined,
        function (err) {
          console.error('Hero duck failed to load:', err);
        }
      );

    var renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.25;
    renderer.setClearColor(0x000000, 0);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
    renderer.setSize(width, height);
    container.appendChild(renderer.domElement);

    var controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.enablePan = false;
    controls.enableZoom = false;
    controls.autoRotate = true;
    controls.autoRotateSpeed = 1.1;
    controls.addEventListener('start', function () { controls.autoRotate = false; });
    controls.addEventListener('end', function () { controls.autoRotate = true; });

    window.addEventListener('themechange', function (e) { applyTheme(e.detail.theme); });
    applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');

    function resize() {
      width = container.clientWidth;
      height = container.clientHeight;
      if (!width || !height) return;
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      renderer.setSize(width, height);
      fitDuck();
    }
    var ro = new ResizeObserver(resize);
    ro.observe(container);

    var running = false;
    function animate() {
      if (!running) return;
      duckRoot.rotation.y += 0.006;
      controls.update();
      renderer.render(scene, camera);
      requestAnimationFrame(animate);
    }

    var io = new IntersectionObserver(
      function (entries) {
        var visible = entries.some(function (e) { return e.isIntersecting; });
        if (visible && !running) {
          running = true;
          requestAnimationFrame(animate);
        } else if (!visible) {
          running = false;
        }
      },
      { threshold: 0.01 }
    );
    io.observe(container);
  }
})();
