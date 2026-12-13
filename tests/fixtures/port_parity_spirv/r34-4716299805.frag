#version 450
layout(set = 0, binding = 0, r32ui) readonly uniform uimage2D img;
layout(location = 0) out uint color;
layout(location = 1) flat in int mode;
void main() {
    switch (mode) {
        case 0: color = 0u; break;
        case 1: color = imageLoad(img, ivec2(0)).r & 0xffu; break;
    }
}
