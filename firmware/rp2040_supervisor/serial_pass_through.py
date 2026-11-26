
from machine import UART, Pin
import sys
import uselect

# UART0: GP29 TX, GP28 RX
uart = UART(
    0,
    baudrate=115200,
    bits=8,
    parity=None,
    stop=1,
    tx=Pin(28),
    rx=Pin(29)
)

poll = uselect.poll()
poll.register(sys.stdin, uselect.POLLIN)

print("UART0 Passthrough Started")

while True:
    # USB -> UART
    if poll.poll(0):
        data = sys.stdin.buffer.read(1)
        if data:
            uart.write(data)

    # UART -> USB
    if uart.any():
        data = uart.read()
        if data:
            sys.stdout.buffer.write(data)