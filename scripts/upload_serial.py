"""Reliable Wokwi RFC2217 MicroPython file uploader. Install: pip install pyserial"""
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
import base64
import re
import serial
import time

DEVICES = {"climate": 4000, "power": 4001, "security": 4002}

def _read_until(port, marker, timeout=12):
    deadline = time.monotonic() + timeout
    result = bytearray()
    while time.monotonic() < deadline:
        result.extend(port.read(4096))
        if marker in result:
            return bytes(result)
    raise TimeoutError(
        f"Нет ответа MicroPython ({marker!r}). "
        f"Проверьте порт Wokwi и отсутствие других подключений к REPL. "
        f"Последний вывод: {bytes(result[-300:])!r}"
    )

def _paste(port, statement):
    # Ctrl-E: paste mode; Ctrl-D: execute pasted Python code.
    port.write(b"\x05")
    _read_until(port, b"paste mode; Ctrl-C to cancel, Ctrl-D to finish", 10)
    for line in statement.splitlines():
        port.write(line.encode("ascii") + b"\r")
        time.sleep(0.005)
    port.write(b"\x04")
    return _read_until(port, b">>>", 15)

def upload_to_esp32(device):
    if device not in DEVICES:
        raise ValueError("Неизвестное устройство: " + device)
    source = ROOT / "wokwi" / device / "main.py"
    if not source.is_file():
        raise FileNotFoundError(source)
    data = source.read_bytes()
    port_number = DEVICES[device]
    print(f"{device}: передача {len(data)} байт, порт {port_number}")
    with serial.serial_for_url(
        f"rfc2217://127.0.0.1:{port_number}",
        baudrate=115200, timeout=0.3,
    ) as port:
        # Ctrl-C stops an existing application; Ctrl-B exits raw REPL
        # if a previous mpremote command left it active.
        port.write(b"\x03\x03\x02")
        time.sleep(0.5)
        port.reset_input_buffer()
        port.write(b"\r")
        _read_until(port, b">>>", 10)

        response = _paste(port, "import os, ubinascii\nf=open('/main.py.tmp','wb')")
        if b"Traceback" in response:
            raise RuntimeError(response.decode("utf-8", "replace"))
        for offset in range(0, len(data), 192):
            chunk = base64.b64encode(data[offset:offset + 192]).decode("ascii")
            response = _paste(port, f"f.write(ubinascii.a2b_base64('{chunk}'))")
            if b"Traceback" in response:
                raise RuntimeError(response.decode("utf-8", "replace"))
        response = _paste(
            port,
            "f.close()\n"
            "try:\n"
            " os.remove('/main.py')\n"
            "except OSError:\n"
            " pass\n"
            "os.rename('/main.py.tmp','/main.py')\n"
            "print('UPLOAD_OK', os.stat('/main.py')[6])"
        )
        if b"Traceback" in response or f"UPLOAD_OK {len(data)}".encode() not in response:
            raise RuntimeError("Не подтверждена запись main.py: " + response.decode("utf-8", "replace"))
        print("main.py записан; размер подтверждён.")
        # MicroPython soft reboot: executes /main.py on restart.
        port.write(b"\x04")
        time.sleep(0.5)
    print("Устройство перезапущено. Проверьте телеметрию в консоли Wokwi.")
if __name__ == '__main__':
 import argparse
 parser=argparse.ArgumentParser()
 parser.add_argument('device', choices=list(DEVICES))
 upload_to_esp32(parser.parse_args().device)
