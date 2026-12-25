"""K1 Mini Ubuntu short test. Run in a writable directory on eMMC."""
import ctypes as c
import os
import re
import statistics
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import zlib
from concurrent.futures import ProcessPoolExecutor


def temp():
    return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000


def compress(data):
    start = time.monotonic()
    count = 0
    while time.monotonic() - start < 5:
        zlib.compress(data, 1)
        count += 1
    return count


def gpu():
    cl = c.CDLL("libOpenCL.so.1")
    ptr = c.c_void_p
    platform, device = ptr(), ptr()
    error = c.c_int()

    def check(code):
        if code:
            raise RuntimeError(f"OpenCL {code}")

    check(cl.clGetPlatformIDs(1, c.byref(platform), None))
    check(cl.clGetDeviceIDs(platform, c.c_ulonglong(4), 1, c.byref(device), None))
    name = c.create_string_buffer(128)
    check(cl.clGetDeviceInfo(device, 0x102B, c.c_size_t(128), name, None))
    print("GPU", name.value.decode())
    for func in (cl.clCreateContext, cl.clCreateCommandQueue, cl.clCreateBuffer):
        func.restype = ptr
    ctx = ptr(cl.clCreateContext(None, 1, c.byref(device), None, None, c.byref(error)))
    check(error.value)
    queue = ptr(cl.clCreateCommandQueue(ctx, device, c.c_ulonglong(0), c.byref(error)))
    check(error.value)
    size = c.c_size_t(8 << 20)
    buf = ptr(cl.clCreateBuffer(ctx, c.c_ulonglong(1), size, None, c.byref(error)))
    check(error.value)
    try:
        target = c.create_string_buffer(size.value)
        start = time.perf_counter()
        for i in range(64):
            check(cl.clEnqueueFillBuffer(queue, buf, c.byref(c.c_ubyte(i)),
                                        c.c_size_t(1), c.c_size_t(0), size, 0, None, None))
        check(cl.clFinish(queue))
        elapsed = time.perf_counter() - start
        check(cl.clEnqueueReadBuffer(queue, buf, 1, c.c_size_t(0), size, target, 0, None, None))
        if target.raw != bytes([63]) * size.value:
            raise RuntimeError("GPU readback mismatch")
        print("OpenCL fill MiB/s", round(512 / elapsed))
    finally:
        cl.clReleaseMemObject(buf)
        cl.clReleaseCommandQueue(queue)
        cl.clReleaseContext(ctx)


def run():
    print("available KiB", Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0])
    print("start C", temp())
    data = bytes(range(256)) * 4096
    for n in (1, 4):
        with ProcessPoolExecutor(n) as pool:
            start = time.monotonic()
            jobs = [pool.submit(compress, data) for _ in range(n)]
            samples = []
            while not all(job.done() for job in jobs):
                samples.append(temp())
                if samples[-1] >= 80:
                    raise RuntimeError("hot board")
                time.sleep(0.1)
            print(n, "workers MiB/s", round(sum(j.result() for j in jobs) /
                                           (time.monotonic() - start), 1), "peak C", max(samples))
    src, dst = bytearray(32 << 20), bytearray(32 << 20)
    start = time.perf_counter()
    for _ in range(32):
        dst[:] = src
    print("RAM copy MiB/s", round(1024 / (time.perf_counter() - start)))
    if shutil.disk_usage(".").free < 512 << 20:
        raise RuntimeError("low space")
    for mode in ("if=/dev/zero of=test.bin oflag=direct conv=fdatasync",
                 "if=test.bin of=/dev/null iflag=direct"):
        start = time.perf_counter()
        subprocess.run(["dd", "bs=1M", "count=64", "status=none", *mode.split()], check=True)
        print(mode, "MiB/s", round(64 / (time.perf_counter() - start), 1))
    try:
        gpu()
    except (RuntimeError, OSError, AttributeError) as error:
        print("GPU incomplete", error)
    model = "/usr/share/model/"
    result = subprocess.run(["rknn_common_test", model + "RK3566_RK3568/mobilenet_v1.rknn",
                             model + "cat_224x224.jpg", "100"],
                            capture_output=True, text=True, timeout=30)
    result.check_returncode()
    timings = sorted(map(float, re.findall(r"Elapse Time = ([0-9.]+)ms", result.stdout)))
    if len(timings) != 100:
        raise RuntimeError(f"unexpected NPU sample count: {len(timings)}")
    print("MobileNet 100 runs ms: median", statistics.median(timings),
          "p95", timings[94], "max", timings[-1])
    print("end C", temp())


if __name__ == "__main__":
    root = Path.cwd()
    with tempfile.TemporaryDirectory(dir=root) as work:
        os.chdir(work)
        try:
            run()
        finally:
            os.chdir(root)
