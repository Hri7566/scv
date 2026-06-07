#!/usr/bin/env python3
"""
n64stream.py - Stream OBS output to N64 via SummerCart64 + UNFLoader protocol

Pipeline:
  OBS (custom FFmpeg output, UDP) -> this script -> RLE compress -> SC64 FT232H -> N64

Usage:
  python3 n64stream.py --fps 15 --serial SC64xxxxxx

Dependencies:
  sudo pacman -S libftdi

OBS Setup:
  Settings -> Output -> Output Mode: Advanced
  Recording tab -> Type: Custom FFmpeg Output (FFmpeg)
  File path or URL: udp://127.0.0.1:1234
  Container Format: mpegts
  Video Encoder: mpeg2video (or any; decoded via ffmpeg subprocess)
"""

import argparse
import ctypes
import subprocess
import sys
import threading
import time
import struct
from collections import deque

# -------------------------------------------------------------------------
# Constants
# -------------------------------------------------------------------------

FRAME_W = 320
FRAME_H = 240
FRAME_PIXELS = FRAME_W * FRAME_H
FRAME_BYTES_RGB565 = FRAME_PIXELS * 2  # 153,600 bytes per raw frame

# UNFLoader USB protocol datatypes
DATATYPE_TEXT       = 0x01
DATATYPE_RAWBINARY  = 0x02
DATATYPE_HEARTBEAT  = 0x05

# SC64 deployer command IDs
SC64_CMD_RESET     = b'R'
SC64_CMD_USB_WRITE = b'U'  # args[0]=datatype, args[1]=length, data=payload

# Stats window for throughput display
STATS_WINDOW = 30  # frames

# -------------------------------------------------------------------------
# libftdi direct interface
# Replicates sc64deployer's FtdiDevice open sequence without usb_reset,
# which would flash the screen and potentially reboot the N64.
# -------------------------------------------------------------------------

class FtdiDirect:
    def __init__(self, serial: str):
        self.lib = ctypes.CDLL("libftdi1.so.2")
        self._setup_argtypes()
        self.ctx = self.lib.ftdi_new()
        if not self.ctx:
            raise RuntimeError("ftdi_new() failed")
        self.lib.ftdi_set_interface(self.ctx, 1)  # INTERFACE_A
        desc = f"s:0x0403:0x6014:{serial}".encode()
        result = self.lib.ftdi_usb_open_string(self.ctx, desc)
        if result != 0:
            raise RuntimeError(f"ftdi_usb_open_string() failed: {result}")
        self.lib.ftdi_set_latency_timer(self.ctx, 16)

    def _setup_argtypes(self):
        lib = self.lib
        lib.ftdi_new.restype = ctypes.c_void_p
        lib.ftdi_usb_open_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.ftdi_usb_open_string.restype = ctypes.c_int
        lib.ftdi_set_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.ftdi_set_interface.restype = ctypes.c_int
        lib.ftdi_set_latency_timer.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
        lib.ftdi_set_latency_timer.restype = ctypes.c_int
        lib.ftdi_write_data.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.ftdi_write_data.restype = ctypes.c_int
        lib.ftdi_read_data.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.ftdi_read_data.restype = ctypes.c_int
        lib.ftdi_usb_close.argtypes = [ctypes.c_void_p]
        lib.ftdi_free.argtypes = [ctypes.c_void_p]

    def write(self, data: bytes) -> int:
        buf = ctypes.create_string_buffer(data)
        return self.lib.ftdi_write_data(self.ctx, buf, len(data))

    def read(self, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        n = self.lib.ftdi_read_data(self.ctx, buf, size)
        return buf.raw[:max(0, n)]

    def close(self):
        self.lib.ftdi_usb_close(self.ctx)
        self.lib.ftdi_free(self.ctx)


# -------------------------------------------------------------------------
# SC64 deployer wire protocol
# From sc64deployer/src/sc64/link.rs:
#   send:     b"CMD" + id(1) + args[0](4BE) + args[1](4BE) + data
#   response: b"CMP"/"ERR"/"PKT" + id(1) + length(4BE) + data
# -------------------------------------------------------------------------

def sc64_send_command(dev: FtdiDirect, cmd_id: bytes, arg0: int, arg1: int, data: bytes = b''):
    packet = (
        b"CMD" +
        cmd_id +
        struct.pack(">I", arg0) +
        struct.pack(">I", arg1) +
        data
    )
    dev.write(packet)


def sc64_read_response(dev: FtdiDirect, expected_id: bytes, timeout: float = 10.0) -> bytes:
    """
    Read response from SC64, skipping async PKT packets from the N64.
    Returns response data on CMP, raises on ERR or timeout.
    """
    deadline = time.monotonic() + timeout

    while True:
        # Read 8 bytes: 3 token + 1 id + 4 length
        buf = bytearray()
        while len(buf) < 8:
            if time.monotonic() > deadline:
                raise TimeoutError("SC64 response timeout")
            chunk = dev.read(8 - len(buf))
            if chunk:
                buf += chunk

        token  = bytes(buf[0:3])
        pkt_id = bytes(buf[3:4])
        length = struct.unpack(">I", buf[4:8])[0]

        # Read payload
        data = bytearray()
        while len(data) < length:
            if time.monotonic() > deadline:
                raise TimeoutError("SC64 response data timeout")
            chunk = dev.read(length - len(data))
            if chunk:
                data += chunk

        if token == b"PKT":
            # Async packet from N64 side — discard and keep waiting
            continue
        elif token == b"ERR":
            raise RuntimeError(f"SC64 command error (id={pkt_id})")
        elif token == b"CMP":
            if pkt_id != expected_id:
                raise RuntimeError(
                    f"SC64 response id mismatch: got {pkt_id}, expected {expected_id}"
                )
            return bytes(data)
        else:
            raise RuntimeError(f"SC64 unexpected token: {token!r}")


def sc64_usb_write(dev: FtdiDirect, datatype: int, payload: bytes):
    """Send a UNFLoader packet to the N64 via SC64 USB write command."""
    sc64_send_command(dev, SC64_CMD_USB_WRITE, datatype, len(payload), payload)
    #sc64_read_response(dev, SC64_CMD_USB_WRITE)


def sc64_reset(dev: FtdiDirect):
    """Send SC64 reset command to put it in a known state."""
    sc64_send_command(dev, SC64_CMD_RESET, 0, 0)
    sc64_read_response(dev, SC64_CMD_RESET)


def sc64_send_heartbeat(dev: FtdiDirect):
    """Send UNFLoader heartbeat packet to the N64."""
    # protocol version 2, heartbeat version 1
    payload = bytes([0x00, 0x02, 0x00, 0x01])
    sc64_usb_write(dev, DATATYPE_HEARTBEAT, payload)


# -------------------------------------------------------------------------
# RLE compression (RGB565, big-endian pixels)
# -------------------------------------------------------------------------

def rle_encode(frame_rgb565: bytes) -> bytes:
    """
    Encode a raw RGB565 frame with run-length encoding.

    Format per run:
        [high_byte: 1][low_byte: 1][count: 1]  = 3 bytes
    count is 1..255 (never 0).

    Worst case output: FRAME_PIXELS * 3 = 230,400 bytes
    Typical output for video: 20,000 - 80,000 bytes
    """
    out = bytearray()
    data = frame_rgb565
    i = 0
    length = len(data)

    while i < length:
        hi = data[i]
        lo = data[i + 1]
        count = 1
        j = i + 2
        while count < 255 and j + 1 < length and data[j] == hi and data[j + 1] == lo:
            count += 1
            j += 2
        out.append(hi)
        out.append(lo)
        out.append(count)
        i += count * 2

    return bytes(out)


# -------------------------------------------------------------------------
# FFmpeg subprocess: receive UDP MPEG-TS from OBS, output raw RGB565
# -------------------------------------------------------------------------

def build_ffmpeg_cmd(udp_port: int, fps: int) -> list:
    return [
        "ffmpeg",
        "-loglevel", "error",
        "-i", f"udp://127.0.0.1:{udp_port}?buffer_size=1048576",
        "-vf", f"scale={FRAME_W}:{FRAME_H},fps={fps}",
        "-pix_fmt", "rgb565be",
        "-f", "rawvideo",
        "-flush_packets", "1",
        "pipe:1",
    ]


# -------------------------------------------------------------------------
# Frame reader thread
# -------------------------------------------------------------------------

def frame_reader(proc: subprocess.Popen, queue: deque, max_queue: int, stop_event: threading.Event):
    while not stop_event.is_set():
        buf = bytearray()
        remaining = FRAME_BYTES_RGB565
        while remaining > 0:
            chunk = proc.stdout.read(remaining)
            if not chunk:
                if proc.poll() is not None:
                    print("[reader] FFmpeg exited.", file=sys.stderr)
                    stop_event.set()
                return
            buf += chunk
            remaining -= len(chunk)
        if len(queue) >= max_queue:
            queue.popleft()
        queue.append(bytes(buf))


def stderr_printer(proc: subprocess.Popen):
    for line in proc.stderr:
        print(f"[ffmpeg] {line.decode().rstrip()}", file=sys.stderr)


# response drainer thread
def response_drainer(dev: FtdiDirect, stop_event: threading.Event):
    while not stop_event.is_set():
        try:
            chunk = dev.read(64)
            if chunk:
                pass  # discard — just keeping the buffer clear
        except:
            pass
        time.sleep(0.001)


# -------------------------------------------------------------------------
# Main streaming loop
# -------------------------------------------------------------------------

def stream(args):
    print(f"[n64stream] Opening SC64 (serial: {args.serial})...")
    try:
        dev = FtdiDirect(args.serial)
    except Exception as e:
        print(f"[n64stream] Failed to open SC64: {e}", file=sys.stderr)
        sys.exit(1)

    #print(f"[n64stream] Sending reset...")
    #try:
    #    sc64_reset(dev)
    #    print("[n64stream] Waiting for N64 to boot...")
    #except Exception as e:
    #    print(f"[n64stream] Reset failed: {e}", file=sys.stderr)
    #    dev.close()
    #    sys.exit(1)

    print(f"[n64stream] Sending heartbeat...")
    try:
        sc64_send_heartbeat(dev)
        print(f"[n64stream] Heartbeat OK.")
    except Exception as e:
        print(f"[n64stream] Heartbeat failed: {e}", file=sys.stderr)
        dev.close()
        sys.exit(1)

    print(f"[n64stream] Starting FFmpeg (listening on UDP port {args.udp_port})...")
    print(f"            In OBS: set custom output URL to udp://127.0.0.1:{args.udp_port}")
    print(f"            Container: mpegts | Target: {FRAME_W}x{FRAME_H} @ {args.fps}fps")

    cmd = build_ffmpeg_cmd(args.udp_port, args.fps)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)

    stop_event = threading.Event()
    frame_queue = deque()

    threading.Thread(
        target=frame_reader,
        args=(proc, frame_queue, 4, stop_event),
        daemon=True,
    ).start()

    threading.Thread(
        target=stderr_printer,
        args=(proc,),
        daemon=True,
    ).start()

    threading.Thread(
        target=response_drainer,
        args=(dev, stop_event),
        daemon=True
    )

    print("[n64stream] Waiting for OBS stream...")
    while not frame_queue and not stop_event.is_set():
        time.sleep(0.05)

    if stop_event.is_set():
        print("[n64stream] FFmpeg exited before producing any frames.", file=sys.stderr)
        dev.close()
        sys.exit(1)

    print("[n64stream] Streaming started!")

    frame_count = 0
    compress_times = deque(maxlen=STATS_WINDOW)
    send_times = deque(maxlen=STATS_WINDOW)
    compressed_sizes = deque(maxlen=STATS_WINDOW)
    frame_interval = 1.0 / args.fps

    try:
        while not stop_event.is_set():
            t_start = time.monotonic()

            if not frame_queue:
                time.sleep(0.001)
                continue

            raw_frame = frame_queue.popleft()

            t0 = time.monotonic()
            compressed = rle_encode(raw_frame)
            t1 = time.monotonic()
            compress_times.append(t1 - t0)
            compressed_sizes.append(len(compressed))

            print(f"[n64stream] Sending frame {frame_count + 1}, size: {len(compressed)} bytes, queue: {len(frame_queue)}")

            t2 = time.monotonic()
            try:
                sc64_usb_write(dev, DATATYPE_RAWBINARY, compressed)
            except Exception as e:
                print(f"[n64stream] SC64 write error: {e}", file=sys.stderr)
                break
            t3 = time.monotonic()
            send_times.append(t3 - t2)

            frame_count += 1

            if frame_count % STATS_WINDOW == 0:
                avg_compress_ms = sum(compress_times) / len(compress_times) * 1000
                avg_send_ms = sum(send_times) / len(send_times) * 1000
                avg_size = sum(compressed_sizes) / len(compressed_sizes)
                ratio = avg_size / FRAME_BYTES_RGB565 * 100
                throughput_kbps = (avg_size / max(sum(send_times) / len(send_times), 1e-9)) / 1024
                print(
                    f"[frame {frame_count:06d}] "
                    f"compress: {avg_compress_ms:.1f}ms  "
                    f"send: {avg_send_ms:.1f}ms  "
                    f"size: {avg_size/1024:.1f}KB ({ratio:.0f}%)  "
                    f"throughput: {throughput_kbps:.0f}KB/s"
                )

            elapsed = time.monotonic() - t_start
            sleep_for = frame_interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

    except KeyboardInterrupt:
        print("\n[n64stream] Interrupted.")

    finally:
        print("[n64stream] Shutting down...")
        stop_event.set()
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
        dev.close()
        print(f"[n64stream] Done. Sent {frame_count} frames.")


# -------------------------------------------------------------------------
# Entry point
# -------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Stream OBS video to N64 via SummerCart64 (SC64 deployer protocol)"
    )
    parser.add_argument(
        "--serial", required=True,
        help="SC64 serial number (from pylibftdi.Driver().list_devices() or sc64deployer list)"
    )
    parser.add_argument(
        "--fps", type=int, default=15,
        help="Target framerate (default: 15)"
    )
    parser.add_argument(
        "--udp-port", type=int, default=1234,
        help="UDP port to receive OBS stream on (default: 1234)"
    )
    args = parser.parse_args()

    if args.fps < 1 or args.fps > 30:
        print("Warning: fps should be between 1 and 30 for N64 USB bandwidth.")

    stream(args)


if __name__ == "__main__":
    main()
