#version 450
layout(set = 0, binding = 0, r32ui) readonly uniform uimage2D img;
layout(location = 0) out uint color;
void main() {
    uint px = imageLoad(img, ivec2(0)).r;
    uint lut[2] = {0u, 1u};
    color = px & 0xffu;
}
