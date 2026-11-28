#include <metal_stdlib>
using namespace metal;

struct Uniforms {
    float phase;
    float strength;
    float motionGate;
};

constexpr sampler lensSampler(coord::normalized, address::clamp_to_edge, filter::linear);
constant float pi = 3.14159265;

float3 lensSample(texture2d<float> pair, float2 uv, float side, float2 texel) {
    // Bilinear taps stay inside the selected shot, even next to the packing seam.
    uv = clamp(uv, 0.5 * texel, 1.0 - 0.5 * texel);
    return pair.sample(lensSampler, float2(0.5 * (uv.x + side), uv.y)).rgb;
}

bool resolvedPixel(texture2d<float> pair, texture2d<float, access::write> output, uint2 pixel, float phase) {
    if (pixel.x >= output.get_width() || pixel.y >= output.get_height()) return true;
    uint width = output.get_width() / 2;
    if (pixel.x >= width) {
        output.write(float4(0.0), pixel);
        return true;
    }
    if (phase == 0.0 || phase == 1.0) {
        uint offset = phase == 0.0 ? 0 : width;
        output.write(pair.read(uint2(pixel.x + offset, pixel.y)), pixel);
        return true;
    }
    return false;
}

float3 opticalBlend(float3 left, float3 right, float matte) {
    return pow(mix(pow(left, float3(2.2)), pow(right, float3(2.2)), matte), float3(1.0 / 2.2));
}

float3 smear(texture2d<float> pair, float2 uv, float side, float2 texel,
             float2 trail, float separation) {
    float3 light = float3(0.0);
    // Keep neighboring taps close enough to avoid repeated copies of an edge.
    int radius = clamp(int(ceil(length(trail / texel) / 3.0)), 1, 24);
    float normalization = float((radius + 1) * (radius + 1));
    for (int tap = -radius; tap <= radius; ++tap) {
        float2 at = uv + (float(tap) / float(radius)) * trail;
        float3 sample = lensSample(pair, at, side, texel);
        float weight = float(radius + 1 - abs(tap)) / normalization;
        light += weight * pow(sample, float3(2.2));
    }
    // Small color fringes sit along the moving seam, like lateral lens aberration.
    float r = lensSample(pair, uv + float2(separation, 0.0), side, texel).r;
    float b = lensSample(pair, uv - float2(separation, 0.0), side, texel).b;
    light.r = mix(light.r, pow(r, 2.2), 0.18);
    light.b = mix(light.b, pow(b, 2.2), 0.18);
    return light;
}

kernel void whip(texture2d<float> pair [[texture(0)]],
                 texture2d<float, access::write> output [[texture(1)]],
                 constant Uniforms& settings [[buffer(0)]],
                 uint2 pixel [[thread_position_in_grid]]) {
    float t = settings.phase;
    if (resolvedPixel(pair, output, pixel, t)) return;

    float2 texel = 1.0 / float2(output.get_width() / 2, output.get_height());
    float2 uv = (float2(pixel) + 0.5) * texel;
    float amount = settings.strength;
    float speed = pow(sin(pi * t), 1.4) * amount;
    float seam = mix(1.20, -0.20, smoothstep(0.0, 1.0, t));
    float roll = 0.24 * (uv.y - 0.5) + 0.048 * sin(pi * (uv.y - 0.5));
    float edge = uv.x - seam + speed * roll;
    float halo = exp(-pow(edge / 0.17, 2.0));
    float softness = 0.025 + 0.13 * speed;
    float matte = smoothstep(-softness, softness, edge);

    float pull = 0.065 * speed * halo;
    float widthOfSmear = speed * (0.022 + 0.082 * halo);
    float2 trail = widthOfSmear * float2(1.0, 0.21 * (uv.y - 0.5));
    float dispersion = 0.009 * speed * halo;
    float3 light = float3(0.0);
    if (matte < 1.0) {
        light += (1.0 - matte) * smear(pair, uv + float2(pull * t, 0.0), 0.0, texel, trail, dispersion);
    }
    if (matte > 0.0) {
        light += matte * smear(pair, uv - float2(pull * (1.0 - t), 0.0), 1.0, texel, trail, -dispersion);
    }
    float3 color = pow(light, float3(1.0 / 2.2));
    output.write(float4(color, 1.0), pixel);
}

kernel void refract(texture2d<float> pair [[texture(0)]],
                    texture2d<float, access::write> output [[texture(1)]],
                    constant Uniforms& settings [[buffer(0)]],
                    uint2 pixel [[thread_position_in_grid]]) {
    float t = settings.phase;
    if (resolvedPixel(pair, output, pixel, t)) return;
    float2 texel = 1.0 / float2(output.get_width() / 2, output.get_height());
    float2 uv = (float2(pixel) + 0.5) * texel;
    float pulse = sin(pi * t) * settings.strength;
    float seam = mix(1.14, -0.14, smoothstep(0.0, 1.0, t));
    float wave = 2.0 * pi * (0.91 * uv.y - 0.68 * t);
    float edge = uv.x - seam + 0.11 * pulse * sin(wave);
    float lens = exp(-pow(edge / 0.13, 2.0)) * pulse;
    float2 normal = float2(0.029 + 0.024 * sin(19.0 * edge), 0.019 * cos(wave));
    float3 left = lensSample(pair, uv + normal * lens, 0.0, texel);
    float3 right = lensSample(pair, uv - normal * lens, 1.0, texel);
    float3 color = opticalBlend(left, right, smoothstep(-0.009, 0.017 + 0.067 * pulse, edge));
    float caustic = 0.16 * lens * exp(-pow((edge - 0.021) / 0.014, 2.0));
    caustic *= 0.55 + 0.45 * cos(wave);
    color += (1.0 - color) * float3(0.65, 0.88, 1.0) * caustic;
    output.write(float4(color, 1.0), pixel);
}

kernel void iris(texture2d<float> pair [[texture(0)]],
                 texture2d<float, access::write> output [[texture(1)]],
                 constant Uniforms& settings [[buffer(0)]],
                 uint2 pixel [[thread_position_in_grid]]) {
    float t = settings.phase;
    if (resolvedPixel(pair, output, pixel, t)) return;
    float2 size = float2(output.get_width() / 2, output.get_height());
    float2 texel = 1.0 / size;
    float2 uv = (float2(pixel) + 0.5) * texel;
    float2 radial = uv - 0.5;
    float2 circular = radial * float2(size.x / size.y, 1.0);
    float pulse = sin(pi * t) * settings.strength;
    float angle = atan2(circular.y, circular.x) + 0.18 * pulse;
    float step = 2.0 * pi / 7.0;
    float polygon = length(circular) * cos(angle - step * floor(angle / step + 0.5));
    float radius = mix(-0.04, 0.63, smoothstep(0.0, 1.0, t));
    float edge = radius - polygon;
    float halo = exp(-pow(edge / 0.064, 2.0));
    float softness = 0.009 + 0.026 * pulse;
    float matte = smoothstep(-softness, softness, edge);
    float3 left = lensSample(pair, uv + radial * 0.057 * pulse * halo, 0.0, texel);
    float3 right = lensSample(pair, uv - radial * (0.044 + 0.13 * halo) * pulse, 1.0, texel);
    float3 color = opticalBlend(left, right, matte);
    output.write(float4(color, 1.0), pixel);
}

constant float3 lumaWeights = float3(0.2126, 0.7152, 0.0722);

kernel void luma(texture2d<float> pair [[texture(0)]],
                 texture2d<float, access::write> output [[texture(1)]],
                 constant Uniforms& settings [[buffer(0)]],
                 uint2 pixel [[thread_position_in_grid]]) {
    float t = settings.phase;
    if (resolvedPixel(pair, output, pixel, t)) return;
    float2 texel = 1.0 / float2(output.get_width() / 2, output.get_height());
    float2 uv = (float2(pixel) + 0.5) * texel;
    float pulse = sin(pi * t) * settings.strength;
    float3 left = lensSample(pair, uv, 0.0, texel);
    float3 right = lensSample(pair, uv, 1.0, texel);
    float level = dot(right, lumaWeights);
    float bleed = dot(lensSample(pair, uv + texel * float2(4.0, -4.0), 1.0, texel), lumaWeights);
    level = mix(level, bleed, 0.27);
    float threshold = mix(1.19, -0.21, smoothstep(0.0, 1.0, t));
    float edge = level - threshold + 0.09 * (uv.y - uv.x) * pulse;
    float softness = 0.047 + 0.096 * (1.0 - settings.strength);
    float matte = smoothstep(-softness, softness, edge);
    float3 color = opticalBlend(left, right, matte);
    float light = exp(-pow(edge / 0.048, 2.0)) * pulse * 0.20;
    color += (1.0 - color) * float3(1.0, 0.88, 0.60) * light;
    output.write(float4(color, 1.0), pixel);
}

float2 imageGradient(texture2d<float> pair, float2 uv, float side, float2 texel) {
    float2 dx = float2(0.018, 0.0);
    float2 dy = float2(0.0, 0.010);
    float horizontal = dot(lensSample(pair, uv + dx, side, texel) - lensSample(pair, uv - dx, side, texel), lumaWeights);
    float vertical = dot(lensSample(pair, uv + dy, side, texel) - lensSample(pair, uv - dy, side, texel), lumaWeights);
    return float2(horizontal, vertical);
}

kernel void morph(texture2d<float> pair [[texture(0)]],
                  texture2d<float, access::write> output [[texture(1)]],
                  constant Uniforms& settings [[buffer(0)]],
                  uint2 pixel [[thread_position_in_grid]]) {
    float t = settings.phase;
    if (resolvedPixel(pair, output, pixel, t)) return;
    float2 texel = 1.0 / float2(output.get_width() / 2, output.get_height());
    float2 uv = (float2(pixel) + 0.5) * texel;
    float amount = sin(pi * t) * settings.strength;
    float2 radial = uv - 0.5;
    float2 a = imageGradient(pair, uv, 0.0, texel);
    float2 b = imageGradient(pair, uv, 1.0, texel);
    float2 flow = float2(0.15, 0.11) * (b - a);
    float bend = sin(11.0 * radial.y + 3.1 * t) * sin(8.0 * radial.x - 1.90 * t);
    float2 field = flow + float2(0.11 * radial.x + 0.024 * bend, -0.11 * radial.y + 0.032 * bend);
    float3 left = lensSample(pair, uv + field * amount, 0.0, texel);
    float3 right = lensSample(pair, uv - field * amount, 1.0, texel);
    float progress = smoothstep(0.10, 0.91, t);
    float local = dot(right - left, lumaWeights) + 0.30 * bend;
    float matte = clamp(progress + 0.36 * amount * local, 0.0, 1.0);
    output.write(float4(opticalBlend(left, right, matte), 1.0), pixel);
}

/*
Metal adaptation of GridFlip by TimDonselaar, ported to GL Transitions by gre.
https://github.com/gl-transitions/gl-transitions/blob/550b99a7964118e4579f87be3c87e79ec085b29d/transitions/GridFlip.glsl

MIT License
Copyright (c) 2017-present gl-transitions contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/

float gridRandom(float2 cell) {
    float3 value = fract(float3(cell.x, cell.y, cell.x) * 0.1031);
    value += dot(value, value.yzx + 33.33);
    return fract((value.x + value.y) * value.z);
}

float gridShadow(float2 coordinate, float2 halfSize, float blur) {
    float2 distance = abs(coordinate) - halfSize;
    float edge = length(max(distance, 0.0)) + min(max(distance.x, distance.y), 0.0);
    return 1.0 - smoothstep(-blur, blur, edge);
}

struct GridLayer {
    float3 color;
    float alpha;
    float depth;
    bool flat;
};

kernel void gridflip(texture2d<float> pair [[texture(0)]],
                     texture2d<float, access::write> output [[texture(1)]],
                     constant Uniforms& settings [[buffer(0)]],
                     uint2 pixel [[thread_position_in_grid]]) {
    float phase = settings.phase;
    if (resolvedPixel(pair, output, pixel, phase)) return;

    float2 dimensions = float2(output.get_width() / 2, output.get_height());
    float2 texel = 1.0 / dimensions;
    float2 uv = (float2(pixel) + 0.5) * texel;
    float2 frame = float2(dimensions.x / dimensions.y, 1.0);
    float2 grid = float2(4.0, 5.0);
    float2 cell = floor(uv * grid);
    float2 tile = frame / grid;
    float side = min(tile.x, tile.y);
    float open = smoothstep(0.0, 0.10, phase) * (1.0 - smoothstep(0.90, 1.0, phase));
    float gap = mix(0.015, 0.048, settings.strength) * side * open;
    float2 halfTile = tile * 0.5 - gap;
    float eye = 2.2 * max(tile.x, tile.y);
    float journey = clamp((phase - 0.06) / 0.88, 0.0, 1.0);
    float2 light = float2(-0.45, -0.30);
    float edgeAA = 1.3 / dimensions.y;
    GridLayer nearest = {float3(0.0), 0.0, 1e9, true};
    GridLayer second = nearest;
    float shadow = 0.0;

    for (int y = -1; y <= 1; ++y) {
        for (int x = -1; x <= 1; ++x) {
            float2 neighbor = cell + float2(float(x), float(y));
            if (any(neighbor < 0.0) || any(neighbor >= grid)) continue;
            float wave = (neighbor.x + neighbor.y) / (grid.x + grid.y - 2.0);
            float order = mix(wave, gridRandom(neighbor + 7.31), 0.18);
            float turn = clamp((journey - order * 0.55) / 0.45, 0.0, 1.0);
            turn = mix(turn, smoothstep(0.0, 1.0, turn), 0.70);
            bool flat = turn <= 0.0 || turn >= 1.0;
            float cosTurn = flat ? (turn == 0.0 ? 1.0 : -1.0) : cos(pi * turn);
            float sinTurn = flat ? 0.0 : sin(pi * turn);
            float2 center = (neighbor + 0.5) * tile;
            float2 local = uv * frame - center;

            float lift = 0.05 * open * side + 0.35 * halfTile.x * sinTurn;
            float2 shadowSize = float2(halfTile.x * abs(cosTurn) + 0.5 * lift, halfTile.y);
            float cast = gridShadow(local + light * lift, shadowSize, 0.01 * side + 0.5 * lift);
            shadow = max(shadow, cast * (0.24 * open + 0.34 * sinTurn * sinTurn));

            // Intersect the viewing ray with a card rotated around its vertical centerline.
            float denominator = eye * cosTurn - local.x * sinTurn;
            if (abs(denominator) < 1e-6) continue;
            float depth = eye * cosTurn / denominator;
            if (depth <= 0.0) continue;
            float3 hit = float3(depth * local, eye * (1.0 - depth));
            float u = hit.x * cosTurn - hit.z * sinTurn;
            float a = halfTile.x * cosTurn * eye / (eye + halfTile.x * sinTurn);
            float b = -halfTile.x * cosTurn * eye / (eye - halfTile.x * sinTurn);
            float dx = min(local.x - min(a, b), max(a, b) - local.x);
            float dy = (halfTile.y - abs(hit.y)) / depth;
            float border = min(dx, dy);
            float feather = max(min(edgeAA, gap), edgeAA * min(8.0 * sinTurn, 1.0));
            float alpha = clamp(0.5 + border / max(2.0 * feather, 1e-6), 0.0, 1.0);
            if (alpha == 0.0) continue;

            bool front = cosTurn > 0.0;
            float2 source = (center + float2(front ? u : -u, hit.y)) / frame;
            float3 color = lensSample(pair, source, front ? 0.0 : 1.0, texel);
            if (!flat) {
                float lighting = abs(cosTurn) + (front ? sinTurn : -sinTurn) * light.x;
                color *= mix(0.44, 1.0, clamp(lighting, 0.0, 1.0));
                color += 0.12 * sinTurn * (1.0 - smoothstep(0.0, 3.0 * edgeAA, border));
            }

            GridLayer layer = {color, alpha, depth, flat};
            if (depth < nearest.depth) {
                second = nearest;
                nearest = layer;
            } else if (depth < second.depth) {
                second = layer;
            }
        }
    }

    float3 color = float3(0.036, 0.028, 0.031) * (1.0 - shadow);
    color = mix(color, second.color * (second.flat ? 1.0 - 0.3 * shadow : 1.0), second.alpha);
    color = mix(color, nearest.color * (nearest.flat ? 1.0 - 0.3 * shadow : 1.0), nearest.alpha);
    output.write(float4(color, 1.0), pixel);
}
