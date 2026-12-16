/* Equivalentes antigos das funções do Windows 10 1607+ que o Qt 6 usa (ver fallbacks.c). */
#pragma once
#include <windows.h>

int ponte_simulate_old_windows(void);
INT_PTR ponte_missing(void);

/* user32 */
UINT WINAPI fb_GetDpiForWindow(HWND hwnd);
UINT WINAPI fb_GetDpiForSystem(void);
UINT WINAPI fb_GetSystemDpiForProcess(HANDLE process);
int WINAPI fb_GetSystemMetricsForDpi(int index, UINT dpi);
BOOL WINAPI fb_SystemParametersInfoForDpi(UINT action, UINT param, PVOID pv, UINT winini, UINT dpi);
BOOL WINAPI fb_AdjustWindowRectExForDpi(LPRECT rect, DWORD style, BOOL menu, DWORD exstyle, UINT dpi);
BOOL WINAPI fb_EnableNonClientDpiScaling(HWND hwnd);
BOOL WINAPI fb_SetProcessDpiAwarenessContext(HANDLE ctx);
HANDLE WINAPI fb_SetThreadDpiAwarenessContext(HANDLE ctx);
HANDLE WINAPI fb_GetThreadDpiAwarenessContext(void);
HANDLE WINAPI fb_GetWindowDpiAwarenessContext(HWND hwnd);
BOOL WINAPI fb_AreDpiAwarenessContextsEqual(HANDLE a, HANDLE b);
BOOL WINAPI fb_IsValidDpiAwarenessContext(HANDLE ctx);
int WINAPI fb_GetAwarenessFromDpiAwarenessContext(HANDLE ctx);
UINT WINAPI fb_GetDpiFromDpiAwarenessContext(HANDLE ctx);
HANDLE WINAPI fb_GetDpiAwarenessContextForProcess(HANDLE process);
int WINAPI fb_SetThreadDpiHostingBehavior(int value);
BOOL WINAPI fb_LogicalToPhysicalPointForPerMonitorDPI(HWND hwnd, LPPOINT pt);
BOOL WINAPI fb_PhysicalToLogicalPointForPerMonitorDPI(HWND hwnd, LPPOINT pt);

/* kernel32 */
HRESULT WINAPI fb_SetThreadDescription(HANDLE thread, PCWSTR text);
HRESULT WINAPI fb_GetThreadDescription(HANDLE thread, PWSTR *text);
BOOL WINAPI fb_SetThreadInformation(HANDLE thread, int cls, LPVOID info, DWORD size);
BOOL WINAPI fb_GetThreadInformation(HANDLE thread, int cls, LPVOID info, DWORD size);

/* d3d12 e uiautomationcore */
HRESULT WINAPI fb_D3D12SerializeVersionedRootSignature(const void *desc, void **blob, void **error);
HRESULT WINAPI fb_UiaRaiseNotificationEvent(void *provider, int kind, int processing,
                                            void *display, void *activity);
