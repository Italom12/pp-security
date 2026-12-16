/* Equivalentes antigos (Windows 8.1 / 10 1511) das funções novas que o Qt 6 usa.
 * Só são chamados quando o Windows não tem a função verdadeira. */
#include "fallbacks.h"

/* Contextos de DPI são "pseudo-handles" fixos: -1 sem DPI, -2 sistema, -3 por monitor,
 * -4 por monitor v2, -5 sem DPI com GDI escalado. */
#define CTX_UNAWARE ((HANDLE)(INT_PTR)-1)
#define CTX_SYSTEM ((HANDLE)(INT_PTR)-2)
#define CTX_PER_MONITOR ((HANDLE)(INT_PTR)-3)

typedef HRESULT(WINAPI *GetDpiForMonitor_t)(HMONITOR, int, UINT *, UINT *);
typedef HRESULT(WINAPI *SetProcessDpiAwareness_t)(int);
typedef HRESULT(WINAPI *GetProcessDpiAwareness_t)(HANDLE, int *);

static FARPROC shcore(const char *name)
{
    HMODULE h = GetModuleHandleA("shcore.dll");
    if (!h)
        h = LoadLibraryA("shcore.dll");
    return h ? GetProcAddress(h, name) : 0;
}

int ponte_simulate_old_windows(void)
{
    /* PPSEC_PONTE_SIMULAR=1 testa os equivalentes num Windows novo. */
    char v[4];
    return GetEnvironmentVariableA("PPSEC_PONTE_SIMULAR", v, sizeof v) > 0 && v[0] == '1';
}

INT_PTR ponte_missing(void)
{
    SetLastError(ERROR_CALL_NOT_IMPLEMENTED);
    return 0;
}

static int process_awareness(void)
{
    GetProcessDpiAwareness_t f = (GetProcessDpiAwareness_t)shcore("GetProcessDpiAwareness");
    int a = 0;
    if (f && SUCCEEDED(f(0, &a)))
        return a; /* 0 sem DPI, 1 sistema, 2 por monitor */
    return IsProcessDPIAware() ? 1 : 0;
}

static HANDLE awareness_to_ctx(int a)
{
    return a == 2 ? CTX_PER_MONITOR : a == 1 ? CTX_SYSTEM : CTX_UNAWARE;
}

UINT WINAPI fb_GetDpiForSystem(void)
{
    HDC dc = GetDC(0);
    UINT dpi = dc ? (UINT)GetDeviceCaps(dc, LOGPIXELSX) : 96;
    if (dc)
        ReleaseDC(0, dc);
    return dpi ? dpi : 96;
}

UINT WINAPI fb_GetSystemDpiForProcess(HANDLE process)
{
    (void)process;
    return fb_GetDpiForSystem();
}

UINT WINAPI fb_GetDpiForWindow(HWND hwnd)
{
    GetDpiForMonitor_t f = (GetDpiForMonitor_t)shcore("GetDpiForMonitor");
    UINT x = 0, y = 0;
    if (process_awareness() == 2 && f
        && SUCCEEDED(f(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), 0, &x, &y)) && x)
        return x;
    return fb_GetDpiForSystem();
}

int WINAPI fb_GetSystemMetricsForDpi(int index, UINT dpi)
{
    int v = GetSystemMetrics(index);
    UINT sys = fb_GetDpiForSystem();
    switch (index) { /* contagens e sinalizadores não escalam */
    case SM_CMONITORS: case SM_CMOUSEBUTTONS: case SM_MOUSEPRESENT: case SM_SWAPBUTTON:
    case SM_REMOTESESSION: case SM_DIGITIZER: case SM_MAXIMUMTOUCHES: case SM_SAMEDISPLAYFORMAT:
        return v;
    }
    return (dpi && sys && dpi != sys) ? MulDiv(v, (int)dpi, (int)sys) : v;
}

BOOL WINAPI fb_SystemParametersInfoForDpi(UINT action, UINT param, PVOID pv, UINT winini, UINT dpi)
{
    (void)dpi;
    return SystemParametersInfoW(action, param, pv, winini);
}

BOOL WINAPI fb_AdjustWindowRectExForDpi(LPRECT rect, DWORD style, BOOL menu, DWORD exstyle, UINT dpi)
{
    (void)dpi;
    return AdjustWindowRectEx(rect, style, menu, exstyle);
}

BOOL WINAPI fb_EnableNonClientDpiScaling(HWND hwnd)
{
    (void)hwnd;
    return TRUE;
}

BOOL WINAPI fb_SetProcessDpiAwarenessContext(HANDLE ctx)
{
    SetProcessDpiAwareness_t f = (SetProcessDpiAwareness_t)shcore("SetProcessDpiAwareness");
    INT_PTR c = (INT_PTR)ctx;
    int a = (c == -3 || c == -4) ? 2 : c == -2 ? 1 : 0;
    if (f) {
        HRESULT hr = f(a);
        if (SUCCEEDED(hr) || hr == E_ACCESSDENIED) /* já definido: tudo bem */
            return TRUE;
        SetLastError(ERROR_INVALID_PARAMETER);
        return FALSE;
    }
    return a ? SetProcessDPIAware() : TRUE;
}

HANDLE WINAPI fb_SetThreadDpiAwarenessContext(HANDLE ctx)
{
    (void)ctx; /* não existe por thread antes do 1607: devolve o do processo */
    return awareness_to_ctx(process_awareness());
}

HANDLE WINAPI fb_GetThreadDpiAwarenessContext(void)
{
    return awareness_to_ctx(process_awareness());
}

HANDLE WINAPI fb_GetWindowDpiAwarenessContext(HWND hwnd)
{
    (void)hwnd;
    return awareness_to_ctx(process_awareness());
}

HANDLE WINAPI fb_GetDpiAwarenessContextForProcess(HANDLE process)
{
    (void)process;
    return awareness_to_ctx(process_awareness());
}

int WINAPI fb_GetAwarenessFromDpiAwarenessContext(HANDLE ctx)
{
    INT_PTR c = (INT_PTR)ctx;
    if (c == -2)
        return 1;
    if (c == -3 || c == -4)
        return 2;
    if (c == -1 || c == -5)
        return 0;
    return -1; /* DPI_AWARENESS_INVALID */
}

BOOL WINAPI fb_AreDpiAwarenessContextsEqual(HANDLE a, HANDLE b)
{
    return fb_GetAwarenessFromDpiAwarenessContext(a) == fb_GetAwarenessFromDpiAwarenessContext(b)
        && fb_GetAwarenessFromDpiAwarenessContext(a) != -1;
}

BOOL WINAPI fb_IsValidDpiAwarenessContext(HANDLE ctx)
{
    INT_PTR c = (INT_PTR)ctx;
    return c <= -1 && c >= -5;
}

UINT WINAPI fb_GetDpiFromDpiAwarenessContext(HANDLE ctx)
{
    return (INT_PTR)ctx == -2 ? fb_GetDpiForSystem() : 0;
}

int WINAPI fb_SetThreadDpiHostingBehavior(int value)
{
    (void)value;
    return 0; /* DPI_HOSTING_BEHAVIOR_DEFAULT */
}

BOOL WINAPI fb_LogicalToPhysicalPointForPerMonitorDPI(HWND hwnd, LPPOINT pt)
{
    return LogicalToPhysicalPoint(hwnd, pt);
}

BOOL WINAPI fb_PhysicalToLogicalPointForPerMonitorDPI(HWND hwnd, LPPOINT pt)
{
    return PhysicalToLogicalPoint(hwnd, pt);
}

/* kernel32 */
HRESULT WINAPI fb_SetThreadDescription(HANDLE thread, PCWSTR text)
{
    (void)thread; (void)text; /* nome da thread só serve para depuração */
    return S_OK;
}

HRESULT WINAPI fb_GetThreadDescription(HANDLE thread, PWSTR *text)
{
    (void)thread;
    if (text)
        *text = 0;
    return E_NOTIMPL;
}

BOOL WINAPI fb_SetThreadInformation(HANDLE thread, int cls, LPVOID info, DWORD size)
{
    (void)thread; (void)cls; (void)info; (void)size; /* economia de energia: ignorar é seguro */
    return TRUE;
}

BOOL WINAPI fb_GetThreadInformation(HANDLE thread, int cls, LPVOID info, DWORD size)
{
    (void)thread; (void)cls; (void)info; (void)size;
    SetLastError(ERROR_NOT_SUPPORTED);
    return FALSE;
}

/* d3d12 (1607+): o Qt Widgets não usa Direct3D 12; responder "não suportado" é seguro. */
HRESULT WINAPI fb_D3D12SerializeVersionedRootSignature(const void *desc, void **blob, void **error)
{
    (void)desc;
    if (blob)
        *blob = 0;
    if (error)
        *error = 0;
    return E_NOTIMPL;
}

/* uiautomationcore (1709+): avisos para leitores de tela; sem a função, só não avisa. */
HRESULT WINAPI fb_UiaRaiseNotificationEvent(void *provider, int kind, int processing,
                                            void *display, void *activity)
{
    (void)provider; (void)kind; (void)processing; (void)display; (void)activity;
    return S_OK;
}
