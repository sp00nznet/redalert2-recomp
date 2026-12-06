#include <windows.h>
#include <stdio.h>
__declspec(noinline) int __stdcall answer(int value) {
    __asm {
        mov eax, value
        add eax, 2
    }
}
int main(void) {
    __writefsdword(0x14, __readfsdword(0x14));
    printf("%d %lu\n", answer(40), (unsigned long)GetCurrentProcessId());
    return answer(40) == 42 ? 0 : 1;
}
