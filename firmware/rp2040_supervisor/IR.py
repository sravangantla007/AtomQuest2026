
from machine import Pin, PWM
import time

# ============================================================
# AtomQuest - RP2040 IR Remote Transmitter
# Custom protocol compatible with your STM8 fan firmware
# IR output: GPIO16
# ============================================================

IR_PIN = 16
IR_ADDRESS = 0xAF

# Custom command set
CMD_ALL_OFF        = 0x00
CMD_SET_RAW_SPEED  = 0x01
CMD_SET_LEVEL      = 0x02
CMD_TOGGLE_POWER   = 0x03
CMD_SET_LIGHT_MODE = 0x04
CMD_STEP_UP        = 0x05
CMD_STEP_DOWN      = 0x06
CMD_POWER_ON       = 0x07

# Lighting modes
LIGHT_DEBUG          = 0
LIGHT_LEVEL           = 1
LIGHT_DARK            = 2
LIGHT_NIGHT_FULL      = 3
LIGHT_NIGHT_TRIANGLE  = 4
LIGHT_SINGLE          = 5

# 38 kHz IR carrier
ir = PWM(Pin(IR_PIN))
ir.freq(38000)
ir.duty_u16(0)

# ============================================================
# LOW LEVEL IR FUNCTIONS
# ============================================================

def ir_mark(duration_us):
    """38 kHz carrier ON."""
    ir.duty_u16(32768)
    time.sleep_us(duration_us)
    ir.duty_u16(0)


def ir_space(duration_us):
    """Carrier OFF."""
    ir.duty_u16(0)
    time.sleep_us(duration_us)


# ============================================================
# CUSTOM FRAME ENCODER
#
# Frame:
# [ADDRESS] [COMMAND] [DATA_H] [DATA_L]
#
# DATA_H:
# Bits 7..4 = CRC
# Bits 0..3 = Extra data
#
# CRC = (ADDRESS XOR COMMAND XOR DATA_H_LOW
#        XOR DATA_L) & 0x0F
#
# All 32 bits transmitted MSB first.
# ============================================================

def make_frame(command, data_h=0, data_l=0):

    data_h_low = data_h & 0x0F

    crc = (
        IR_ADDRESS ^
        command ^
        data_h_low ^
        data_l
    ) & 0x0F

    data_h = (crc << 4) | data_h_low

    frame = (
        (IR_ADDRESS << 24) |
        (command << 16) |
        (data_h << 8) |
        data_l
    )

    return frame


def transmit_frame(frame):

    # Leader: 9ms mark + 4.5ms space
    ir_mark(9000)
    ir_space(4500)

    # 32 bits, MSB first
    for i in range(31, -1, -1):

        bit = (frame >> i) & 1

        # Data mark
        ir_mark(560)

        if bit:
            ir_space(1690)
        else:
            ir_space(560)

    # End mark
    ir_mark(560)
    ir.duty_u16(0)

    # Frame separation
    time.sleep_ms(40)


def send_command(command, data_h=0, data_l=0):

    frame = make_frame(command, data_h, data_l)

    print("TX FRAME: 0x{:08X}".format(frame))
    print("ADDR: 0xAF | CMD: 0x{:02X} | DATA_H: 0x{:02X} | DATA_L: 0x{:02X}".format(
        command,
        (frame >> 8) & 0xFF,
        frame & 0xFF
    ))

    transmit_frame(frame)


# ============================================================
# FAN CONTROL FUNCTIONS
# ============================================================

def fan_off():
    send_command(CMD_ALL_OFF)


def fan_on():
    send_command(CMD_POWER_ON)


def fan_toggle():
    send_command(CMD_TOGGLE_POWER)


def set_level(level):

    if level < 1 or level > 6:
        print("ERROR: Level must be between 1 and 6")
        return

    send_command(CMD_SET_LEVEL, 0, level)


def speed_up():
    send_command(CMD_STEP_UP)


def speed_down():
    send_command(CMD_STEP_DOWN)


def set_raw_speed(speed):

    if speed < 0 or speed > 511:
        print("ERROR: Speed must be between 0 and 511")
        return

    # 9-bit speed
    data_h = (speed >> 8) & 0x01
    data_l = speed & 0xFF

    send_command(CMD_SET_RAW_SPEED, data_h, data_l)


def set_light_mode(mode):

    if mode < 0 or mode > 5:
        print("ERROR: Lighting mode must be 0 to 5")
        return

    send_command(CMD_SET_LIGHT_MODE, 0, mode)


# ============================================================
# INTERACTIVE SHELL
# ============================================================

def help_menu():

    print("""
=================================================
          ATOMQUEST RP2040 IR SHELL
=================================================

POWER:
  on                 Restore last saved speed
  off                Stop fan
  toggle             Toggle power

SPEED:
  level 1            Set level 1
  level 2            Set level 2
  level 3            Set level 3
  level 4            Set level 4
  level 5            Set level 5
  level 6            Set level 6

  up                 Increase speed
  down               Decrease speed

RAW SPEED:
  speed 0            Stop
  speed 200          Custom speed
  speed 265          Custom speed
  speed 330          Custom speed
  speed 395          Custom speed
  speed 455          Custom speed
  speed 511          Maximum

LIGHTING:
  light 0            Debug HUD
  light 1            Speed level LEDs
  light 2            Dark mode
  light 3            Full night lighting
  light 4            Triangle lighting
  light 5            Single LED

OTHER:
  help               Show commands
  quit               Exit shell loop

=================================================
""")


def shell():

    print("\nATOMQUEST RP2040 TRANSMITTER")
    print("IR output: GPIO16")
    print("Carrier: 38 kHz")
    print("Type 'help' for commands.\n")

    help_menu()

    while True:

        try:
            command = input("ATOMQUEST> ").strip().lower()

            if not command:
                continue

            args = command.split()

            action = args[0]

            if action == "help":
                help_menu()

            elif action == "on":
                fan_on()

            elif action == "off":
                fan_off()

            elif action == "toggle":
                fan_toggle()

            elif action == "up":
                speed_up()

            elif action == "down":
                speed_down()

            elif action == "level":

                if len(args) != 2:
                    print("Usage: level 1..6")
                    continue

                set_level(int(args[1]))

            elif action == "speed":

                if len(args) != 2:
                    print("Usage: speed 0..511")
                    continue

                set_raw_speed(int(args[1]))

            elif action == "light":

                if len(args) != 2:
                    print("Usage: light 0..5")
                    continue

                set_light_mode(int(args[1]))

            elif action == "quit":
                print("Shell stopped.")
                break

            else:
                print("Unknown command. Type 'help'.")

        except ValueError:
            print("Invalid number.")

        except KeyboardInterrupt:
            print("\nInterrupted.")

            ir.duty_u16(0)


# ============================================================
# START
# ============================================================


shell()
