#version 450
layout(binding=0, r32ui) readonly uniform uimage2D img;
layout(location=0) out uint color;
void main() {
    color = clamp(0u,(clamp(imageLoad(img, ivec2(0)).r,0u,7u),0u),7u);
}
