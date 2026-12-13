#version 450
layout(location = 0) out vec4 o;
void main() {
    float a[2] = {1.0, 2.0};
    if (gl_FragCoord.x > 1.0) a = float[2](3.0, 4.0);
    o = vec4(a[0] + a[1]);
}
