#version 450
layout(binding=0, r32ui) readonly uniform uimage2D img;
layout(location=0) out uint color;
uint pick(uint x, uint y) { return x + y; }
void main() {
    uint v;
    color = clamp(pick((v = clamp(imageLoad(img, ivec2(0)).r, 0u, 7u), 3u), v), 0u, 7u);
}
