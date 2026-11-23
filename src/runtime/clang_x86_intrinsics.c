/* clang-cl 18 declares this MSVC intrinsic but does not emit its instruction. */
#if defined(__clang__) && defined(_M_IX86)
__declspec(naked) void __cdecl __writefsdword(unsigned long displacement, unsigned long data_value) {
    __asm {
        mov ecx, [esp + 4]
        mov eax, [esp + 8]
        mov fs:[ecx], eax
        ret
    }
}
#endif
