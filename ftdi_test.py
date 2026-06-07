import ctypes
import struct
import time

libftdi = ctypes.CDLL("libftdi1.so.2")
libftdi.ftdi_new.restype = ctypes.c_void_p
libftdi.ftdi_usb_open_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
libftdi.ftdi_usb_open_string.restype = ctypes.c_int
libftdi.ftdi_set_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
libftdi.ftdi_set_interface.restype = ctypes.c_int
libftdi.ftdi_set_latency_timer.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
libftdi.ftdi_set_latency_timer.restype = ctypes.c_int
libftdi.ftdi_write_data.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
libftdi.ftdi_write_data.restype = ctypes.c_int
libftdi.ftdi_read_data.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
libftdi.ftdi_read_data.restype = ctypes.c_int
libftdi.ftdi_usb_close.argtypes = [ctypes.c_void_p]
libftdi.ftdi_free.argtypes = [ctypes.c_void_p]

ctx = libftdi.ftdi_new()
libftdi.ftdi_set_interface(ctx, 1)
libftdi.ftdi_usb_open_string(ctx, b"s:0x0403:0x6014:SC64xxxxxx")
libftdi.ftdi_set_latency_timer(ctx, 16)

def ftdi_write(data: bytes) -> int:
    buf = ctypes.create_string_buffer(data)
    return libftdi.ftdi_write_data(ctx, buf, len(data))

def ftdi_read(size: int) -> bytes:
    buf = ctypes.create_string_buffer(size)
    n = libftdi.ftdi_read_data(ctx, buf, size)
    return buf.raw[:max(0, n)]

# send reset command: CMD + R + args(0,0)
cmd = b"CMD" + b'R' + struct.pack(">II", 0, 0)
print(f"writing reset: {ftdi_write(cmd)} bytes")
time.sleep(0.1)

# read response
resp = ftdi_read(8)
print(f"response: {list(resp)} = {resp}")

libftdi.ftdi_usb_close(ctx)
libftdi.ftdi_free(ctx)
