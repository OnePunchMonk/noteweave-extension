    import {
      ShaderMount,
      meshGradientFragmentShader,
      getShaderColorFromString,
    } from "https://esm.sh/@paper-design/shaders@0.0.72";

    function meshUniforms(opts = {}) {
      const colors = (opts.colors || ["#b75e57", "#f7d3cf", "#e6a3a6", "#fef4b4"]).map(getShaderColorFromString);
      return {
        u_colors: colors,
        u_colorsCount: colors.length,
        u_distortion: opts.distortion ?? 1,
        u_swirl: opts.swirl ?? 0.67,
        u_grainMixer: 0,
        u_grainOverlay: 0.45,
        u_fit: 1,
        u_scale: 1,
        u_rotation: 0,
        u_offsetX: 0,
        u_offsetY: 0,
        u_originX: 0.5,
        u_originY: 0.5,
        u_worldWidth: 0,
        u_worldHeight: 0,
      };
    }

    function mountMesh(target, opts = {}) {
      if (!target) return;
      try {
        new ShaderMount(target, meshGradientFragmentShader, meshUniforms(opts), undefined, opts.speed ?? 1.16, 0, 2);
      } catch (err) {
        console.error("MeshGradient mount failed:", err);
      }
    }

    mountMesh(document.querySelector(".cta-stage-dither"));
    mountMesh(document.querySelector(".crisis-dither"), {
      colors: ["#e6a3a6", "#f7d3cf", "#fef4b4"],
      distortion: 1,
      swirl: 0.52,
      speed: 0,
    });
  
