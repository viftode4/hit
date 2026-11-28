// Fast interactive preview. The export uses a Metal compute pass on the encoded portrait frame.
(() => {
  "use strict";
  const contexts = new WeakMap();
  const effects = {prism: 1, glass: 2, impact: 3};
  const fragment = `
    precision highp float;
    uniform sampler2D frame;
    uniform vec2 sourceScale;
    uniform vec2 coverScale;
    uniform bool videoBackdrop;
    uniform float time;
    uniform float strength;
    uniform int effect;
    varying vec2 uv;

    const float pi = 3.14159265;

    vec3 tex(vec2 p) {
      return texture2D(frame, clamp(vec2(p.x, 1.0 - p.y), vec2(0.001), vec2(0.999))).rgb;
    }

    vec3 at(vec2 p) {
      vec2 point = (clamp(p, 0.0, 1.0) - 0.5) * sourceScale + 0.5;
      bool isPadding = any(lessThan(point, vec2(0.0))) || any(greaterThan(point, vec2(1.0)));
      if (!isPadding) return tex(point);
      if (!videoBackdrop) return vec3(0.0);
      vec2 bg = (p - 0.5) * coverScale + 0.5;
      vec3 color = vec3(0.0);
      for (int y = -1; y <= 1; y++) {
        for (int x = -1; x <= 1; x++) {
          color += tex(bg + vec2(float(x), float(y)) * 0.025) / 9.0;
        }
      }
      return color;
    }

    vec3 prism(vec2 p, float power) {
      vec2 lens = 0.5 + 0.025 * vec2(sin(2.0 * pi * time), cos(2.0 * pi * time));
      vec2 delta = p - lens;
      float edge = smoothstep(0.12, 0.72, length(delta));
      float pulse = sin(pi * time);
      vec2 shift = delta * pow(edge, 1.4) * (0.004 + 0.035 * pulse * pulse) * power;
      return vec3(at(p + shift).r, at(p).g, at(p - shift).b);
    }

    vec3 glass(vec2 p, float power) {
      float a = 2.0 * pi * (0.9 * p.x + 4.7 * p.y - 1.15 * time);
      float b = 2.0 * pi * (4.4 * p.x - 1.8 * p.y + 0.85 * time);
      float pulse = sin(pi * time);
      float amount = power * (0.24 + 0.76 * pulse * pulse);
      vec2 margin = min(p, 1.0 - p);
      float edge = smoothstep(0.0, 0.07, min(margin.x, margin.y));
      vec2 wave = vec2(0.009 * sin(a) + 0.004 * cos(b), 0.008 * sin(b) + 0.003 * cos(a));
      vec3 color = at(p + wave * amount * edge);
      float ridge = 0.5 + 0.5 * cos(a + 0.6 * sin(b));
      float caustic = 0.20 * smoothstep(0.72, 0.995, ridge) * smoothstep(-0.65, 0.85, cos(b)) * amount;
      return color + (1.0 - color) * vec3(1.0, 0.89, 0.65) * caustic;
    }

    vec3 impact(vec2 p, float power) {
      vec2 scale = vec2(0.5625, 1.0);
      vec2 point = (p - 0.5) * scale;
      float r = length(point);
      float q = clamp((time - 0.34) / 0.54, 0.0, 1.0);
      float tail = 1.0 - q;
      float radius = 0.015 + 0.67 * (1.0 - tail * tail);
      float envelope = power * smoothstep(0.0, 0.12, q) * (1.0 - smoothstep(0.58, 1.0, q));
      float x = (r - radius) / 0.037;
      vec2 shift = (point / max(r, 0.0001)) / scale * (0.053 * x * exp(-1.2 * x * x) * envelope);
      vec3 color = at(p + shift);
      float edge = (r - radius - 0.016) / 0.013;
      return color + (1.0 - color) * vec3(0.90, 0.96, 1.0) * (0.13 * exp(-edge * edge) * envelope);
    }

    void main() {
      vec2 point = vec2(uv.x, 1.0 - uv.y);
      vec3 color = effect == 1 ? prism(point, strength) :
                   effect == 2 ? glass(point, strength) : impact(point, strength);
      gl_FragColor = vec4(color, 1.0);
    }`;

  function makeContext(canvas) {
    const gl = canvas.getContext("webgl", {alpha: true, antialias: false});
    if (!gl) return null;
    function compile(type, code) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, code);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
      return shader;
    }
    const program = gl.createProgram();
    gl.attachShader(program, compile(gl.VERTEX_SHADER, `
      attribute vec2 position;
      varying vec2 uv;
      void main() { uv = (position + 1.0) * 0.5; gl_Position = vec4(position, 0.0, 1.0); }
    `));
    gl.attachShader(program, compile(gl.FRAGMENT_SHADER, fragment));
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
    gl.useProgram(program);
    const vertices = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, vertices);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const location = gl.getAttribLocation(program, "position");
    gl.enableVertexAttribArray(location);
    gl.vertexAttribPointer(location, 2, gl.FLOAT, false, 0, 0);
    const texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    for (const direction of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) {
      gl.texParameteri(gl.TEXTURE_2D, direction, gl.CLAMP_TO_EDGE);
    }
    for (const filter of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) {
      gl.texParameteri(gl.TEXTURE_2D, filter, gl.LINEAR);
    }
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    const uniforms = Object.fromEntries(["sourceScale", "coverScale", "videoBackdrop", "time", "strength", "effect"].map(
      (name) => [name, gl.getUniformLocation(program, name)]
    ));
    return {gl, uniforms, source: null, instant: -1};
  }

  window.HitFX = {
    render(canvas, source, {effect, strength, fit, time}) {
      if (!canvas || !source || !Object.hasOwn(effects, effect)) return false;
      const width = source.videoWidth || source.naturalWidth;
      const height = source.videoHeight || source.naturalHeight;
      if (!width || !height || (source.tagName === "VIDEO" && source.readyState < 2)) return false;
      try {
        if (!contexts.has(canvas)) contexts.set(canvas, makeContext(canvas));
        const context = contexts.get(canvas);
        if (!context || context.gl.isContextLost()) return false;
        const {gl, uniforms} = context;
        const size = Math.min(648, Math.ceil((canvas.parentElement.clientWidth || 270) * devicePixelRatio));
        const tall = Math.round(size * 16 / 9);
        if (canvas.width !== size || canvas.height !== tall) {
          canvas.width = size;
          canvas.height = tall;
          gl.viewport(0, 0, size, tall);
        }
        if (context.source !== source || context.instant !== (source.currentTime ?? source.src)) {
          gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
          context.source = source;
          context.instant = source.currentTime ?? source.src;
        }
        const ratio = (size / tall) / (width / height);
        const wide = fit === "fill" ? Math.min(1, ratio) : Math.max(1, ratio);
        const high = fit === "fill" ? Math.min(1, 1 / ratio) : Math.max(1, 1 / ratio);
        gl.uniform2f(uniforms.sourceScale, wide, high);
        gl.uniform2f(uniforms.coverScale, Math.min(1, ratio), Math.min(1, 1 / ratio));
        gl.uniform1i(uniforms.videoBackdrop, source.tagName === "VIDEO" ? 1 : 0);
        gl.uniform1f(uniforms.time, Math.min(1, Math.max(0, time)));
        gl.uniform1f(uniforms.strength, strength);
        gl.uniform1i(uniforms.effect, effects[effect]);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        return true;
      } catch (error) {
        console.warn("Hit shader preview", error);
        contexts.set(canvas, null);
        return false;
      }
    },
  };
})();
