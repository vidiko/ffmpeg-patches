#version 450
layout(location = 0) out vec4 o;
void main() {
    float x = 0.0;
    int m = int(gl_FragCoord.x);
    switch (m) {
        case 0: x = 1.0; break;
        default: x = 2.0;
    }
    o = vec4(x);
}
