    import {
      ShaderMount,
      meshGradientFragmentShader,
      getShaderColorFromString,
    } from "https://esm.sh/@paper-design/shaders@0.0.72";

    const DEFAULT_COLORS = ["#b75e57", "#f7d3cf", "#e6a3a6", "#fef4b4"];

    function meshUniforms(opts) {
      const colors = (opts.colors || DEFAULT_COLORS).map(getShaderColorFromString);
      return {
        u_colors: colors,
        u_colorsCount: colors.length,
        u_distortion: opts.distortion ?? 1,
        u_swirl: opts.swirl ?? 0.67,
        u_grainMixer: opts.grainMixer ?? 0,
        u_grainOverlay: opts.grainOverlay ?? 0.45,
        u_fit: 1,
        u_scale: opts.scale ?? 1,
        u_rotation: opts.rotation ?? 0,
        u_offsetX: opts.offsetX ?? 0,
        u_offsetY: opts.offsetY ?? 0,
        u_originX: 0.5,
        u_originY: 0.5,
        u_worldWidth: 0,
        u_worldHeight: 0,
      };
    }

    function mountMesh(target, opts = {}) {
      if (!target) return null;
      try {
        return new ShaderMount(
          target,
          meshGradientFragmentShader,
          meshUniforms(opts),
          undefined,
          opts.speed ?? 1.16,
          0,
          2
        );
      } catch (err) {
        console.error("MeshGradient mount failed:", err);
        return null;
      }
    }

    mountMesh(document.querySelector(".cta-stage-dither"));
    mountMesh(document.querySelector(".hero-bg-dither"));
    mountMesh(document.querySelector(".install-card-logos-dither"), { speed: 0 });

    const PASTEL_MESH = {
      colors: ["#e6a3a6", "#f7d3cf", "#fef4b4"],
      distortion: 1,
      swirl: 0.52,
      grainMixer: 0,
      grainOverlay: 0.45,
      speed: 0,
    };

    mountMesh(document.querySelector(".stress-image-bg"), PASTEL_MESH);
    mountMesh(document.querySelector(".experiments-cell-bg"), PASTEL_MESH);
    document
      .querySelectorAll(".research-cell.empty .research-cell-bg")
      .forEach((el) => mountMesh(el, PASTEL_MESH));
    document
      .querySelectorAll(".agents-slide-bg")
      .forEach((el) => mountMesh(el, PASTEL_MESH));
    document
      .querySelectorAll(".nw-stage-bg")
      .forEach((el) => mountMesh(el, PASTEL_MESH));

  
