#include <metal_stdlib>
using namespace metal;

struct Uniforms {
    float phase;
    float strength;
    float motionGate;
};

constexpr sampler linearEdge(coord::normalized, address::clamp_to_edge, filter::linear);
constant float pi = 3.14159265;

float2 frameUV(uint2 pixel, texture2d<float, access::write> output) {
    return (float2(pixel) + 0.5) / float2(output.get_width(), output.get_height());
}

kernel void prism(texture2d<float> source [[texture(0)]],
                  texture2d<float, access::write> output [[texture(1)]],
                  constant Uniforms& settings [[buffer(0)]],
                  uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float phase = settings.phase;
    float2 lens = 0.5 + 0.025 * float2(sin(2.0 * pi * phase), cos(2.0 * pi * phase));
    float2 radial = uv - lens;
    float edge = smoothstep(0.12, 0.72, length(radial));
    float pulse = sin(pi * phase);
    float2 offset = radial * pow(edge, 1.4) * (0.004 + 0.035 * pulse * pulse) * settings.strength;
    float red = source.sample(linearEdge, uv + offset).r;
    float green = source.sample(linearEdge, uv).g;
    float blue = source.sample(linearEdge, uv - offset).b;
    output.write(float4(red, green, blue, 1.0), pixel);
}

kernel void glass(texture2d<float> source [[texture(0)]],
                  texture2d<float, access::write> output [[texture(1)]],
                  constant Uniforms& settings [[buffer(0)]],
                  uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float phase = settings.phase;
    float a = 2.0 * pi * (0.9 * uv.x + 4.7 * uv.y - 1.15 * phase);
    float b = 2.0 * pi * (4.4 * uv.x - 1.8 * uv.y + 0.85 * phase);
    float pulse = sin(pi * phase);
    float amount = settings.strength * (0.24 + 0.76 * pulse * pulse);
    float2 margin = min(uv, 1.0 - uv);
    float edge = smoothstep(0.0, 0.07, min(margin.x, margin.y));
    float2 wave = float2(0.009 * sin(a) + 0.004 * cos(b), 0.008 * sin(b) + 0.003 * cos(a));
    float3 color = source.sample(linearEdge, uv + wave * amount * edge).rgb;
    float ridge = 0.5 + 0.5 * cos(a + 0.6 * sin(b));
    float caustic = 0.20 * smoothstep(0.72, 0.995, ridge) * smoothstep(-0.65, 0.85, cos(b)) * amount;
    color += (1.0 - color) * float3(1.0, 0.89, 0.65) * caustic;
    output.write(float4(color, 1.0), pixel);
}

kernel void impact(texture2d<float> source [[texture(0)]],
                   texture2d<float, access::write> output [[texture(1)]],
                   constant Uniforms& settings [[buffer(0)]],
                   uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float2 scale = float2(float(output.get_width()) / float(output.get_height()), 1.0);
    float2 radial = (uv - 0.5) * scale;
    float distance = length(radial);
    float progress = saturate((settings.phase - 0.34) / 0.54);
    float remaining = 1.0 - progress;
    float radius = 0.015 + 0.67 * (1.0 - remaining * remaining);
    float reach = settings.strength * smoothstep(0.0, 0.12, progress) *
                  (1.0 - smoothstep(0.58, 1.0, progress));

    // The expanding ring refracts on both sides of its ridge.
    float band = (distance - radius) / 0.037;
    float magnification = 0.053 * band * exp(-1.2 * band * band) * reach;
    float2 offset = radial / max(distance, 0.0001) / scale * magnification;
    float3 color = source.sample(linearEdge, uv + offset).rgb;
    float rim = (distance - radius - 0.016) / 0.013;
    color += (1.0 - color) * float3(0.90, 0.96, 1.0) * (0.13 * exp(-rim * rim) * reach);
    output.write(float4(color, 1.0), pixel);
}

float highlight(float3 rgb) {
    float brightness = max(max(rgb.r, rgb.g), rgb.b);
    return smoothstep(0.62, 0.98, brightness);
}

float grainSample(uint2 pixel, uint frame) {
    uint seed = pixel.x * 1973u + pixel.y * 9277u + frame * 26699u;
    seed = (seed ^ 61u) ^ (seed >> 16u);
    seed *= 9u;
    seed ^= seed >> 4u;
    seed *= 0x27d4eb2du;
    seed ^= seed >> 15u;
    return float(seed & 0x00ffffffu) / 16777215.0;
}

kernel void film(texture2d<float> source [[texture(0)]],
                 texture2d<float, access::write> output [[texture(1)]],
                 constant Uniforms& settings [[buffer(0)]],
                 uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float3 color = source.sample(linearEdge, uv).rgb;
    float2 pixelSize = 1.0 / float2(output.get_width(), output.get_height());

    // Spread the light around bright edges. Subtract the local highlight so
    // a white lamp keeps its neutral core while the surrounding edge warms.
    float scattered = 0.0;
    const float2 offsets[8] = {
        float2(1, 0), float2(-1, 0), float2(0, 1), float2(0, -1),
        float2(0.707, 0.707), float2(-0.707, 0.707),
        float2(0.707, -0.707), float2(-0.707, -0.707)
    };
    for (uint i = 0; i < 8; ++i) {
        float2 delta = offsets[i] * pixelSize;
        scattered += 0.68 * highlight(source.sample(linearEdge, uv + delta * 8.0).rgb);
        scattered += 0.32 * highlight(source.sample(linearEdge, uv + delta * 19.0).rgb);
    }
    float halo = max(0.0, scattered * 0.125 - highlight(color));
    float luma = dot(color, float3(0.2126, 0.7152, 0.0722));
    float3 shaped = mix(color, color * color * (3.0 - 2.0 * color), 0.13);
    shaped = shaped * 0.975 + 0.011;
    float3 filmColor = mix(shaped, float3(dot(shaped, float3(0.2126, 0.7152, 0.0722))), 0.08);
    filmColor += (1.0 - filmColor) * float3(0.38, 0.091, 0.022) * halo;

    uint frame = uint(settings.phase * 100000.0);
    float noise = grainSample(pixel, frame) + grainSample(pixel + uint2(59, 37), frame) - 1.0;
    float density = 0.10 + 0.90 * sin(M_PI_F * clamp(luma, 0.0, 1.0));
    filmColor += noise * density * 0.037;
    output.write(float4(clamp(mix(color, filmColor, settings.strength), 0.0, 1.0), 1.0), pixel);
}

constant float3 rec709Luma = float3(0.2126, 0.7152, 0.0722);

float3 decodeLight(float3 color) {
    return select(color / 12.92, pow((color + 0.055) / 1.055, float3(2.4)), color > 0.04045);
}

float3 encodeLight(float3 linear) {
    return select(linear * 12.92, 1.055 * pow(linear, float3(1.0 / 2.4)) - 0.055, linear > 0.0031308);
}

float haloSeed(float3 color) {
    // Warm practical lights often reach the red channel before luma is white.
    float exposure = mix(dot(color, rec709Luma), max(color.r, max(color.g, color.b)), 0.20);
    return smoothstep(0.62, 0.98, exposure);
}

kernel void halation(texture2d<float> source [[texture(0)]],
                     texture2d<float, access::write> output [[texture(1)]],
                     constant Uniforms& settings [[buffer(0)]],
                     uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float3 color = source.read(pixel).rgb;
    float2 texel = 1.0 / float2(output.get_width(), output.get_height());
    float scattered = 0.0;
    for (uint index = 0; index < 18; ++index) {
        // A spiral covers the disk without leaving the spokes of a ring sampler.
        float radius = sqrt((float(index) + 0.5) / 18.0);
        float angle = float(index) * 2.39996323;
        float2 direction = float2(cos(angle), sin(angle));
        scattered += haloSeed(source.sample(linearEdge, uv + direction * texel * 23.0 * radius).rgb);
    }
    float glow = max(0.0, scattered / 18.0 - 0.75 * haloSeed(color));
    float3 light = decodeLight(color);
    light += (1.0 - light) * float3(1.0, 0.19, 0.048) * (0.38 * glow * settings.strength);
    output.write(float4(encodeLight(clamp(light, 0.0, 1.0)), 1.0), pixel);
}

kernel void silver(texture2d<float> source [[texture(0)]],
                   texture2d<float, access::write> output [[texture(1)]],
                   constant Uniforms& settings [[buffer(0)]],
                   uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float3 color = source.read(pixel).rgb;
    float luma = dot(color, rec709Luma);
    float silver = 0.025 + 0.95 * smoothstep(0.01, 0.96, luma);
    float tone = mix(luma, silver, 0.52);
    float darkStock = smoothstep(0.02, 0.20, luma) * (1.0 - smoothstep(0.20, 0.65, luma));
    float3 grade = tone + 0.37 * (color - luma) + darkStock * float3(-0.020, 0.004, 0.026);
    output.write(float4(clamp(mix(color, grade, settings.strength), 0.0, 1.0), 1.0), pixel);
}

kernel void split_tone(texture2d<float> source [[texture(0)]],
                       texture2d<float, access::write> output [[texture(1)]],
                       constant Uniforms& settings [[buffer(0)]],
                       uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float3 color = source.read(pixel).rgb;
    float luma = dot(color, rec709Luma);
    float shadow = smoothstep(0.025, 0.14, luma) * (1.0 - smoothstep(0.18, 0.65, luma));
    float highlight = smoothstep(0.40, 0.96, luma) * (1.0 - 0.72 * smoothstep(0.91, 1.0, luma));
    // Hold the existing warmer mid-tones, where most skin and wood fall.
    float warmMid = smoothstep(0.06, 0.28, color.r - color.b) *
                    smoothstep(0.17, 0.45, luma) * (1.0 - smoothstep(0.50, 0.77, luma));
    shadow *= 1.0 - 0.70 * warmMid;
    float3 tint = shadow * float3(-0.084, 0.023, 0.103) + highlight * float3(0.072, 0.015, -0.096);
    float gradeLuma = luma + 0.17 * (smoothstep(0.0, 1.0, luma) - luma);
    float3 grade = gradeLuma + 0.96 * (color - luma) + tint;
    output.write(float4(clamp(mix(color, grade, settings.strength), 0.0, 1.0), 1.0), pixel);
}

float motionDifference(float3 a, float3 b) {
    float3 change = abs(a - b);
    return max(max(change.r, change.g), change.b);
}

kernel void afterimage(texture2d<float> source [[texture(0)]],
                       texture2d<float, access::write> output [[texture(1)]],
                       texture2d<float> recent [[texture(2)]],
                       texture2d<float> distant [[texture(3)]],
                       constant Uniforms& settings [[buffer(0)]],
                       uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float3 color = source.read(pixel).rgb;
    float envelope = smoothstep(0.0, 0.18, settings.phase) * (1.0 - smoothstep(0.73, 1.0, settings.phase));
    float amount = settings.strength * envelope * settings.motionGate;
    if (amount == 0.0) {
        output.write(source.read(pixel), pixel);
        return;
    }
    float3 nearEcho = recent.read(pixel).rgb;
    float3 farEcho = distant.read(pixel).rgb;
    float nearChange = smoothstep(0.065, 0.33, motionDifference(color, nearEcho));
    float farChange = smoothstep(0.09, 0.38, motionDifference(color, farEcho));

    // Accumulate lit silhouettes from earlier frames and keep the current subject sharp.
    float3 nearLight = max(0.0, decodeLight(nearEcho) - decodeLight(color));
    float3 farLight = max(0.0, decodeLight(farEcho) - decodeLight(color));
    float nearEnergy = max(nearLight.r, max(nearLight.g, nearLight.b));
    float farEnergy = max(farLight.r, max(farLight.g, farLight.b));
    float3 nearGhost = mix(nearLight, nearEnergy * float3(0.82, 0.12, 0.29), 0.60);
    float3 farGhost = mix(farLight, farEnergy * float3(0.13, 0.55, 0.86), 0.76);
    float3 light = decodeLight(color);
    float3 trail = 0.66 * nearChange * nearGhost + 0.54 * farChange * farGhost;
    light += (1.0 - light) * trail * amount;
    output.write(float4(encodeLight(clamp(light, 0.0, 1.0)), 1.0), pixel);
}

float pulse(float phase, float start, float crest, float end) {
    return smoothstep(start, crest, phase) * (1.0 - smoothstep(crest, end, phase));
}

kernel void rgb_tear(texture2d<float> source [[texture(0)]],
                     texture2d<float, access::write> output [[texture(1)]],
                     constant Uniforms& settings [[buffer(0)]],
                     uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float t = settings.phase;
    float amount = settings.strength * max(0.78 * pulse(t, 0.14, 0.28, 0.40), pulse(t, 0.45, 0.57, 0.80));
    float2 uv = frameUV(pixel, output);
    uint row = uint(floor(uv.y * 36.0));
    float signal = grainSample(uint2(29u, row), uint(floor(18.0 * t))) - 0.5;
    float band = smoothstep(0.18, 0.48, abs(signal));
    float local = amount * (0.12 + 0.88 * band);
    float2 displacement = float2(0.19 * signal * local, 0.0);
    float2 split = float2((0.008 + 0.024 * band) * local, 0.0012 * local);
    float red = source.sample(linearEdge, uv + displacement + split).r;
    float green = source.sample(linearEdge, uv + displacement).g;
    float blue = source.sample(linearEdge, uv + displacement - split).b;
    output.write(float4(red, green, blue, 1.0), pixel);
}

kernel void mosh(texture2d<float> source [[texture(0)]],
                 texture2d<float, access::write> output [[texture(1)]],
                 texture2d<float> recent [[texture(2)]],
                 texture2d<float> distant [[texture(3)]],
                 constant Uniforms& settings [[buffer(0)]],
                 uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float2 grid = float2(20.0, 27.0);
    float2 cell = floor(uv * grid);
    float2 center = (cell + 0.5) / grid;
    float t = settings.phase;
    float amount = settings.strength * settings.motionGate * pulse(t, 0.20, 0.56, 0.90);
    float3 now = source.sample(linearEdge, center).rgb;
    float3 wait = distant.sample(linearEdge, center).rgb;
    float change = motionDifference(now, wait);
    float move = smoothstep(0.05, 0.26, change);
    float key = grainSample(uint2(cell), uint(floor(t * 7.0)));
    float2 direction = float2(2.0 * key - 1.0, 2.0 * (wait.g - now.g));
    float2 drift = direction * move * amount * float2(0.15, 0.09);
    float3 behind = distant.sample(linearEdge, uv + drift).rgb;
    float3 last = recent.sample(linearEdge, uv + 0.48 * drift).rgb;
    float3 color = source.read(pixel).rgb;
    float3 settled = mix(last, behind, 0.64 + 0.27 * key);
    output.write(float4(mix(color, settled, min(0.94, 1.10 * move * amount)), 1.0), pixel);
}

kernel void zoom_burst(texture2d<float> source [[texture(0)]],
                       texture2d<float, access::write> output [[texture(1)]],
                       constant Uniforms& settings [[buffer(0)]],
                       uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float t = settings.phase;
    float amount = settings.strength * pulse(t, 0.20, 0.50, 0.80);
    float2 anchor = float2(0.51, 0.48);
    float2 radial = uv - anchor;
    float reach = 0.38 * amount * smoothstep(0.05, 0.70, length(radial));
    float3 light = float3(0.0);
    float norm = 0.0;
    for (uint k = 0; k < 12; ++k) {
        float distance = float(k) / 11.0;
        float weight = 1.0 - 0.67 * distance;
        float2 point = anchor + radial * (1.0 - 0.11 * amount - distance * reach);
        light += pow(source.sample(linearEdge, point).rgb, float3(2.2)) * weight;
        norm += weight;
    }
    output.write(float4(pow(light / norm, float3(1.0 / 2.2)), 1.0), pixel);
}

kernel void film_burn(texture2d<float> source [[texture(0)]],
                       texture2d<float, access::write> output [[texture(1)]],
                       constant Uniforms& settings [[buffer(0)]],
                       uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float t = settings.phase;
    float amount = settings.strength * pulse(t, 0.05, 0.49, 0.91);
    float anchor = mix(-0.37, 1.07, smoothstep(0.0, 1.0, t));
    float streak = (uv.x - anchor + 0.24 * (uv.y - 0.5)) / 0.20;
    float beam = exp(-streak * streak * 1.18);
    float outer = exp(-pow((streak + 1.02) / 1.37, 2.0));
    float ripple = 0.72 + 0.28 * sin(17.0 * uv.y + 9.0 * t + 3.0 * sin(uv.x * 7.0));
    float3 color = source.read(pixel).rgb;
    float3 light = decodeLight(color);
    float3 flare = beam * float3(1.0, 0.54, 0.13) * ripple + outer * float3(0.28, 0.04, 0.065);
    light += (1.0 - light) * flare * amount * 0.76;
    output.write(float4(encodeLight(clamp(light, 0.0, 1.0)), 1.0), pixel);
}

kernel void kaleidoscope(texture2d<float> source [[texture(0)]],
                         texture2d<float, access::write> output [[texture(1)]],
                         constant Uniforms& settings [[buffer(0)]],
                         uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float t = settings.phase;
    float amount = settings.strength * smoothstep(0.20, 0.42, t) * (1.0 - smoothstep(0.70, 0.91, t));
    float2 scale = float2(float(output.get_width()) / float(output.get_height()), 1.0);
    float2 center = float2(0.51, 0.46);
    float2 radial = (uv - center) * scale;
    float angle = atan2(radial.y, radial.x) + 0.85 * t;
    float wedge = pi / 5.0;
    float mirror = abs(fmod(angle + 4.0 * pi + wedge, 2.0 * wedge) - wedge);
    float pointing = mirror - 0.23 + 0.50 * t;
    float2 reflected = center + length(radial) * float2(cos(pointing), sin(pointing)) / scale;
    reflected = 1.0 - abs(fmod(reflected + 4.0, float2(2.0)) - 1.0);
    float3 original = source.read(pixel).rgb;
    float3 folded = source.sample(linearEdge, reflected).rgb;
    output.write(float4(mix(original, folded, amount), 1.0), pixel);
}

kernel void fold(texture2d<float> source [[texture(0)]],
                 texture2d<float, access::write> output [[texture(1)]],
                 constant Uniforms& settings [[buffer(0)]],
                 uint2 pixel [[thread_position_in_grid]]) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return;
    float2 uv = frameUV(pixel, output);
    float t = settings.phase;
    float amount = settings.strength * pulse(t, 0.10, 0.51, 0.90);
    float diagonal = uv.x + 0.48 * uv.y;
    float sweep = mix(-0.32, 1.75, smoothstep(0.0, 1.0, t));
    float influence = exp(-pow((diagonal - sweep) / 0.39, 2.0));
    float band = 5.7 * diagonal + 1.18 * t;
    float crease = 2.0 * abs(fract(band) - 0.5) - 0.5;
    float3 atPixel = source.read(pixel).rgb;
    float reach = (0.65 + 0.48 * dot(atPixel, rec709Luma)) * amount * influence;
    float2 offset = float2(-0.24, 0.064) * crease * reach;
    float3 color = source.sample(linearEdge, uv + offset).rgb;
    // One facet catches a soft reflected band and the other falls into shade.
    float slope = smoothstep(0.46, 0.54, fract(band));
    color = mix(color, color * (0.77 + 0.42 * slope), 0.74 * reach);
    output.write(float4(clamp(color, 0.0, 1.0), 1.0), pixel);
}
