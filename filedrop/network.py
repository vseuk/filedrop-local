"""Discover usable IPv4 addresses without internet traffic."""
import ipaddress
import socket
import os

def _primary_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            return sock.getsockname()[0]
    except OSError:
        return None

def _adapter_ips():
    if os.name == "nt":
        # IP Helper API, fixed-size MIB_IPADDRROW records (no shell or dependency).
        import ctypes
        import struct
        from ctypes import wintypes
        api = ctypes.windll.iphlpapi.GetIpAddrTable
        api.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG), wintypes.BOOL]
        api.restype = wintypes.DWORD
        size = wintypes.ULONG()
        api(None, ctypes.byref(size), False)
        if not size.value:
            return []
        for _ in range(3):
            buf = ctypes.create_string_buffer(size.value)
            status = api(buf, ctypes.byref(size), False)
            if status == 0:
                count = struct.unpack_from("<I", buf)[0]
                return [socket.inet_ntoa(buf[4+i*24:8+i*24])
                        for i in range(count) if 4+(i+1)*24 <= len(buf)]
            if status != 122:
                break
    elif os.sys.platform.startswith("linux"):
        import fcntl
        import struct
        result = []
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _, name in socket.if_nameindex():
                try:
                    record = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
                    result.append(socket.inet_ntoa(record[20:24]))
                except OSError:
                    pass
        return result
    return []

def list_local_ips():
    primary = _primary_ip()
    try:
        found = _adapter_ips()
    except OSError:
        found = []
    try:
        found += [x[4][0] for x in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    if primary:
        found.insert(0, primary)
    valid = []
    for ip in dict.fromkeys(found):
        try:
            address = ipaddress.IPv4Address(ip)
            if address.is_loopback or address.is_unspecified or address.is_multicast:
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((ip, 0))
            valid.append(ip)
        except (ValueError, OSError):
            pass
    return valid or ["127.0.0.1"]

def get_local_ip():
    return list_local_ips()[0]

def human_size(size):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
