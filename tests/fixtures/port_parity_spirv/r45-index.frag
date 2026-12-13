#version 450
layout(binding=0, r32ui) readonly uniform uimage2D img;
layout(location=0) out uint color;
void main() {
    uint i; uint a[8] = uint[8](0u,1u,2u,3u,4u,5u,6u,7u);
    color = clamp(a[(i = clamp(imageLoad(img, ivec2(0)).r, 0u, 7u), i)], 0u, 7u);
}
