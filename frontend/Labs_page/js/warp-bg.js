import {
  ShaderMount,
  warpFragmentShader,
  WarpPatterns,
  getShaderColorFromString,
  ShaderFitOptions,
  defaultObjectSizing,
} from '@paper-design/shaders';

const PRESETS = {
  light: {
    colors: ['#dceef8', '#e8efe8', '#b8e4f0', '#c8e8e4'],
    proportion: 0.45,
    softness: 1,
    distortion: 0.24,
    swirl: 0.55,
    swirlIterations: 5,
    shape: WarpPatterns.stripes,
    shapeScale: 0.14,
    speed: 0.55,
  },
  dark: {
    colors: ['#0f1419', '#1a2f3d', '#1e4d5c', '#38bdf8'],
    proportion: 0.45,
    softness: 1,
    distortion: 0.28,
    swirl: 0.62,
    swirlIterations: 6,
    shape: WarpPatterns.stripes,
    shapeScale: 0.14,
    speed: 0.6,
  },
};

const MAX_PIXEL_COUNT = 1280 * 720;
const MIN_PIXEL_RATIO = 1;

let shaderMount = null;

function getTheme() {
  return document.documentElement.hasAttribute('data-theme') ? 'dark' : 'light';
}

function buildUniforms(cfg) {
  const colors = cfg.colors.map(getShaderColorFromString);

  return {
    u_colors: colors,
    u_colorsCount: colors.length,
    u_proportion: cfg.proportion,
    u_softness: cfg.softness,
    u_shape: cfg.shape,
    u_shapeScale: cfg.shapeScale,
    u_distortion: cfg.distortion,
    u_swirl: cfg.swirl,
    u_swirlIterations: cfg.swirlIterations,
    u_fit: ShaderFitOptions.cover,
    u_rotation: defaultObjectSizing.rotation ?? 0,
    u_scale: 1,
    u_offsetX: 0,
    u_offsetY: 0,
    u_originX: defaultObjectSizing.originX ?? 0.5,
    u_originY: defaultObjectSizing.originY ?? 0.5,
    u_worldWidth: defaultObjectSizing.worldWidth ?? 1280,
    u_worldHeight: defaultObjectSizing.worldHeight ?? 720,
  };
}

function disposeWarp() {
  if (!shaderMount) return;
  shaderMount.dispose();
  shaderMount = null;
}

function initWarp() {
  if (window.isPerfLite && window.isPerfLite()) return;

  const container = document.getElementById('warp-bg');
  if (!container) return;

  disposeWarp();
  container.replaceChildren();

  const cfg = { ...PRESETS[getTheme()] };
  shaderMount = new ShaderMount(
    container,
    warpFragmentShader,
    buildUniforms(cfg),
    { powerPreference: 'low-power', antialias: false },
    cfg.speed,
    0,
    MIN_PIXEL_RATIO,
    MAX_PIXEL_COUNT
  );
}

function scheduleInit() {
  requestAnimationFrame(initWarp);
}

window.addEventListener('themechange', scheduleInit);

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', scheduleInit);
} else {
  scheduleInit();
}
