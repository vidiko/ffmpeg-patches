#version 450
layout(binding=0,r32ui) readonly uniform uimage2D img;
layout(push_constant) uniform Replay {int mode;};
layout(location=0) out uint color;
void main(){
uint px = imageLoad(img, ivec2(0)).r;
// continued comment \
#if 0
px = 0u;
// continued comment \
#endif
color = px & 0xffu;
}
