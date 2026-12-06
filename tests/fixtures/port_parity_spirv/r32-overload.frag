#version 450
layout(location = 0) out vec4 color;
vec4[1] clamp(bool v, float lo, float hi) {
    discard;
    return vec4[1](vec4(0.0));
}
void main() {
    vec4 tmp[1];
    vec4 x = vec4(0.0);
    for (int i = 0; i < 2; x = vec4(1.0)) {
        tmp = clamp(true, 0.0, 1.0);
        ++i;
    }
    color = x;
}
