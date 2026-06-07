import subprocess
import time

DATATYPE_RAWBINARY = 0x02

# solid red frame RLE encoded: color 0xF800, count 255, repeated
# 320*240 = 76800 pixels, 76800/255 = 301 full runs + 45 remainder
runs = b'\xf8\x00\xff' * 301 + b'\xf8\x00\x2d'  # 301 runs of 255 + 1 run of 45
size = len(runs)
packet = bytes([DATATYPE_RAWBINARY, (size>>16)&0xFF, (size>>8)&0xFF, size&0xFF]) + runs

proc = subprocess.Popen(
    ['sc64deployer', 'debug'],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)
time.sleep(0.5)  # let it initialize
proc.stdin.write(packet)
proc.stdin.flush()
time.sleep(1.0)
print(proc.stdout.read1(1024))
print(proc.stderr.read1(1024))
proc.terminate()
