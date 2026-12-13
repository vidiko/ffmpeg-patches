#version 450
layout(binding=0, r32ui) readonly uniform uimage2D img;
layout(location=0) out uint color;
void main() {
    uint v;
    color = clamp((v = clamp(imageLoad(img, ivec2(0)).r, 0u, 7u), 1u + 2u, v), 0u, 7u);
}
