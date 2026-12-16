"""Código do computador usado para amarrar a licença a uma máquina."""
import ctypes
import hashlib
import sys


def _machine_guid() -> str:
    if sys.platform != "win32":
        return ""
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                             0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        value, _ = winreg.QueryValueEx(key, "MachineGuid")
        winreg.CloseKey(key)
        return str(value)
    except OSError:
        return ""


def _system_volume_serial() -> str:
    if sys.platform != "win32":
        return ""
    serial = ctypes.c_uint32()
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p("C:\\"), None, 0, ctypes.byref(serial), None, None, None, 0)
    return f"{serial.value:08X}" if ok else ""


def machine_code() -> str:
    """Ex.: 'A1B2C-3D4E5-F6A7B-8C9D0'. É o que o cliente informa para receber a licença."""
    raw = f"ppsecurity|{_machine_guid()}|{_system_volume_serial()}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest().upper()[:20]
    return "-".join(digest[i:i + 5] for i in range(0, 20, 5))
