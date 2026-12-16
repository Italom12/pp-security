/* Gerado por gerar_ponte.py: ponte para d3d12.dll. Não editar à mão. */
#include <windows.h>
#include "fallbacks.h"

void *ptr_D3D12CoreCreateLayeredDevice;
__asm__(".text\n.globl stub_D3D12CoreCreateLayeredDevice\nstub_D3D12CoreCreateLayeredDevice:\n jmp *ptr_D3D12CoreCreateLayeredDevice(%rip)\n");
void *ptr_D3D12CoreGetLayeredDeviceSize;
__asm__(".text\n.globl stub_D3D12CoreGetLayeredDeviceSize\nstub_D3D12CoreGetLayeredDeviceSize:\n jmp *ptr_D3D12CoreGetLayeredDeviceSize(%rip)\n");
void *ptr_D3D12CoreRegisterLayers;
__asm__(".text\n.globl stub_D3D12CoreRegisterLayers\nstub_D3D12CoreRegisterLayers:\n jmp *ptr_D3D12CoreRegisterLayers(%rip)\n");
void *ptr_D3D12CreateDevice;
__asm__(".text\n.globl stub_D3D12CreateDevice\nstub_D3D12CreateDevice:\n jmp *ptr_D3D12CreateDevice(%rip)\n");
void *ptr_D3D12CreateRootSignatureDeserializer;
__asm__(".text\n.globl stub_D3D12CreateRootSignatureDeserializer\nstub_D3D12CreateRootSignatureDeserializer:\n jmp *ptr_D3D12CreateRootSignatureDeserializer(%rip)\n");
void *ptr_D3D12CreateVersionedRootSignatureDeserializer;
__asm__(".text\n.globl stub_D3D12CreateVersionedRootSignatureDeserializer\nstub_D3D12CreateVersionedRootSignatureDeserializer:\n jmp *ptr_D3D12CreateVersionedRootSignatureDeserializer(%rip)\n");
void *ptr_D3D12DeviceRemovedExtendedData;
__asm__(".text\n.globl stub_D3D12DeviceRemovedExtendedData\nstub_D3D12DeviceRemovedExtendedData:\n jmp *ptr_D3D12DeviceRemovedExtendedData(%rip)\n");
void *ptr_D3D12EnableExperimentalFeatures;
__asm__(".text\n.globl stub_D3D12EnableExperimentalFeatures\nstub_D3D12EnableExperimentalFeatures:\n jmp *ptr_D3D12EnableExperimentalFeatures(%rip)\n");
void *ptr_D3D12GetDebugInterface;
__asm__(".text\n.globl stub_D3D12GetDebugInterface\nstub_D3D12GetDebugInterface:\n jmp *ptr_D3D12GetDebugInterface(%rip)\n");
void *ptr_D3D12GetInterface;
__asm__(".text\n.globl stub_D3D12GetInterface\nstub_D3D12GetInterface:\n jmp *ptr_D3D12GetInterface(%rip)\n");
void *ptr_D3D12PIXEventsReplaceBlock;
__asm__(".text\n.globl stub_D3D12PIXEventsReplaceBlock\nstub_D3D12PIXEventsReplaceBlock:\n jmp *ptr_D3D12PIXEventsReplaceBlock(%rip)\n");
void *ptr_D3D12PIXGetThreadInfo;
__asm__(".text\n.globl stub_D3D12PIXGetThreadInfo\nstub_D3D12PIXGetThreadInfo:\n jmp *ptr_D3D12PIXGetThreadInfo(%rip)\n");
void *ptr_D3D12PIXNotifyWakeFromFenceSignal;
__asm__(".text\n.globl stub_D3D12PIXNotifyWakeFromFenceSignal\nstub_D3D12PIXNotifyWakeFromFenceSignal:\n jmp *ptr_D3D12PIXNotifyWakeFromFenceSignal(%rip)\n");
void *ptr_D3D12PIXReportCounter;
__asm__(".text\n.globl stub_D3D12PIXReportCounter\nstub_D3D12PIXReportCounter:\n jmp *ptr_D3D12PIXReportCounter(%rip)\n");
void *ptr_D3D12SerializeRootSignature;
__asm__(".text\n.globl stub_D3D12SerializeRootSignature\nstub_D3D12SerializeRootSignature:\n jmp *ptr_D3D12SerializeRootSignature(%rip)\n");
void *ptr_D3D12SerializeVersionedRootSignature;
__asm__(".text\n.globl stub_D3D12SerializeVersionedRootSignature\nstub_D3D12SerializeVersionedRootSignature:\n jmp *ptr_D3D12SerializeVersionedRootSignature(%rip)\n");
void *ptr_GetBehaviorValue;
__asm__(".text\n.globl stub_GetBehaviorValue\nstub_GetBehaviorValue:\n jmp *ptr_GetBehaviorValue(%rip)\n");
void *ptr_SetAppCompatStringPointer;
__asm__(".text\n.globl stub_SetAppCompatStringPointer\nstub_SetAppCompatStringPointer:\n jmp *ptr_SetAppCompatStringPointer(%rip)\n");
void *ptr_ord_101;
__asm__(".text\n.globl stub_ord_101\nstub_ord_101:\n jmp *ptr_ord_101(%rip)\n");
void *ptr_ord_102;
__asm__(".text\n.globl stub_ord_102\nstub_ord_102:\n jmp *ptr_ord_102(%rip)\n");

static const WORD ORDS[] = {101, 102};
static void **const ORD_PTRS[] = {&ptr_ord_101, &ptr_ord_102};
static const char *const NAMES[] = {
    "D3D12CoreCreateLayeredDevice",
    "D3D12CoreGetLayeredDeviceSize",
    "D3D12CoreRegisterLayers",
    "D3D12CreateDevice",
    "D3D12CreateRootSignatureDeserializer",
    "D3D12CreateVersionedRootSignatureDeserializer",
    "D3D12DeviceRemovedExtendedData",
    "D3D12EnableExperimentalFeatures",
    "D3D12GetDebugInterface",
    "D3D12GetInterface",
    "D3D12PIXEventsReplaceBlock",
    "D3D12PIXGetThreadInfo",
    "D3D12PIXNotifyWakeFromFenceSignal",
    "D3D12PIXReportCounter",
    "D3D12SerializeRootSignature",
    "D3D12SerializeVersionedRootSignature",
    "GetBehaviorValue",
    "SetAppCompatStringPointer",
};
static void **const PTRS[] = {
    &ptr_D3D12CoreCreateLayeredDevice,
    &ptr_D3D12CoreGetLayeredDeviceSize,
    &ptr_D3D12CoreRegisterLayers,
    &ptr_D3D12CreateDevice,
    &ptr_D3D12CreateRootSignatureDeserializer,
    &ptr_D3D12CreateVersionedRootSignatureDeserializer,
    &ptr_D3D12DeviceRemovedExtendedData,
    &ptr_D3D12EnableExperimentalFeatures,
    &ptr_D3D12GetDebugInterface,
    &ptr_D3D12GetInterface,
    &ptr_D3D12PIXEventsReplaceBlock,
    &ptr_D3D12PIXGetThreadInfo,
    &ptr_D3D12PIXNotifyWakeFromFenceSignal,
    &ptr_D3D12PIXReportCounter,
    &ptr_D3D12SerializeRootSignature,
    &ptr_D3D12SerializeVersionedRootSignature,
    &ptr_GetBehaviorValue,
    &ptr_SetAppCompatStringPointer,
};
static void *const FALLBACK[] = {
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    (void *)fb_D3D12SerializeVersionedRootSignature,
    0,
    0,
};

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved)
{
    (void)inst; (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        HMODULE real = GetModuleHandleA("d3d12.dll");
        int simulate = ponte_simulate_old_windows();
        for (unsigned i = 0; i < sizeof(NAMES) / sizeof(NAMES[0]); i++) {
            void *p = real ? (void *)GetProcAddress(real, NAMES[i]) : 0;
            if (FALLBACK[i] && (!p || simulate))
                p = FALLBACK[i];
            *PTRS[i] = p ? p : (void *)ponte_missing;
        }
        for (unsigned i = 0; i < 2; i++) {
            void *p = real ? (void *)GetProcAddress(real, (LPCSTR)(ULONG_PTR)ORDS[i]) : 0;
            *ORD_PTRS[i] = p ? p : (void *)ponte_missing;
        }
    }
    return TRUE;
}

extern void *__imp_D3D12CreateDevice;
void *volatile ponte_anchor = &__imp_D3D12CreateDevice;