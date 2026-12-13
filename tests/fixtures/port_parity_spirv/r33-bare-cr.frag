#version 450
layout(binding = 0, rgba32f) readonly uniform image2D img;
layout(location = 0) out vec4 color;
layout(push_constant) uniform Params { bool flag; };
vec4 cla\mp(bool value, float lo, float hi) {
  discard;
  return vec4(0.0);
}
void main() {
  vec4 x = vec4(0.0);
  for (int i = 0; i < 1; x = imageLoad(img, ivec2(0))) {
    x = clamp(flag, 0.0, 1.0);
    ++i;
  }
  color = x;
}
