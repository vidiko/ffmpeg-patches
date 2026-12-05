#version 450
layout(binding=0,r32ui) readonly uniform uimage2D img;
layout(push_constant) uniform Replay {int mode;};
layout(location=0) out uint color;
void main(){
#ifdef STOP
return;
#else
return;
#endif
color = imageLoad(img, ivec2(0)).r & 0xffu;
}
