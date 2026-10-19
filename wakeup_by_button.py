#!/usr/bin/env python3

import lgpio
import time
import threading

# ============================================================
# GPIO
# ============================================================

DATA_GPIO = 17       # Receiver OUT1 -> GPIO17


# ============================================================
# Debug
# ============================================================

DEBUG = True


def debug(*args):
    if DEBUG:
        print(*args)


# ============================================================
# 1527 timing, unit: us
#
# Sync:
#   HIGH ~= 361 us
#   LOW  ~= 11.1 ms
#
# Bit 0:
#   HIGH ~= 361 us
#   LOW  ~= 1.09 ms
#
# Bit 1:
#   HIGH ~= 1.09 ms
#   LOW  ~= 361 us
# ============================================================

SYNC_HIGH_MIN = 200
SYNC_HIGH_MAX = 550

SYNC_LOW_MIN = 8000
SYNC_LOW_MAX = 15000

SHORT_MIN = 200
SHORT_MAX = 600

LONG_MIN = 750
LONG_MAX = 1400

TOTAL_BITS = 24


# ============================================================
# Utility
# ============================================================

def in_range(value, low, high):
    return low <= value <= high


def decode_bit(high_us, low_us):
    """
    Decode one 1527 bit.

    0 = short HIGH + long LOW
    1 = long HIGH + short LOW
    """

    if (
        in_range(high_us, SHORT_MIN, SHORT_MAX)
        and in_range(low_us, LONG_MIN, LONG_MAX)
    ):
        return 0

    if (
        in_range(high_us, LONG_MIN, LONG_MAX)
        and in_range(low_us, SHORT_MIN, SHORT_MAX)
    ):
        return 1

    return None


def decode_final_bit(high_us):
    if in_range(high_us, SHORT_MIN, SHORT_MAX):
        return 0

    if in_range(high_us, LONG_MIN, LONG_MAX):
        return 1

    return None


# ============================================================
# 1527 Receiver
# ============================================================

class Receiver1527:

    def __init__(self, chip, data_gpio, state_callback):

        self.chip = chip
        self.data_gpio = data_gpio
        self.state_callback = state_callback

        self.last_edge_us = None

        self.edges = []

        self.collecting = False

        # 当前逻辑状态
        self.active = False

        # ----------------------------------------------------
        # Register GPIO edge callback
        # ----------------------------------------------------

        self.gpio_callback = lgpio.callback(
            self.chip,
            self.data_gpio,
            lgpio.BOTH_EDGES,
            self._edge_callback
        )

    # ========================================================
    # GPIO edge callback
    # ========================================================

    def _edge_callback(self, chip, gpio, level, tick):

        timestamp_us = tick // 1000

        if self.last_edge_us is None:
            self.last_edge_us = timestamp_us
            return

        duration_us = timestamp_us - self.last_edge_us

        # ====================================================
        # Not currently collecting a frame
        #
        # Look for the HIGH part of the sync pulse.
        # ====================================================

        if not self.collecting:

            # Falling edge:
            #
            # HIGH -> LOW
            #
            # Check whether previous HIGH duration
            # looks like the 361 us sync HIGH.
            if level == 0:

                if in_range(
                    duration_us,
                    SYNC_HIGH_MIN,
                    SYNC_HIGH_MAX
                ):

                    self.collecting = True

                    self.edges = [
                        (self.last_edge_us, 1),
                        (timestamp_us, 0)
                    ]

            self.last_edge_us = timestamp_us
            return

        # ====================================================
        # Collect edge
        # ====================================================

        self.edges.append(
            (timestamp_us, level)
        )

        # ====================================================
        # Verify sync LOW
        # ====================================================

        if len(self.edges) == 3:

            t1, l1 = self.edges[0]
            t2, l2 = self.edges[1]
            t3, l3 = self.edges[2]

            sync_high_us = t2 - t1
            sync_low_us = t3 - t2

            if not in_range(
                sync_low_us,
                SYNC_LOW_MIN,
                SYNC_LOW_MAX
            ):

                self._reset_frame()
                self.last_edge_us = timestamp_us
                return

            debug(
                f"[SYNC] HIGH={sync_high_us} us, "
                f"LOW={sync_low_us} us"
            )

        # ====================================================
        # Check whether 24 bits have arrived
        # ====================================================

        if len(self.edges) >= 2 + TOTAL_BITS * 2:

            self._decode_frame()

        self.last_edge_us = timestamp_us

    # ========================================================
    # Decode complete frame
    # ========================================================

    def _decode_frame(self):

        data_edges = self.edges[2:]

        bits = []

        for i in range(TOTAL_BITS):

            base = i * 2
            is_final_bit = i == TOTAL_BITS - 1

            if base + 1 >= len(data_edges):
                self._invalid_frame("not enough edges")
                return

            high_start, high_level = data_edges[base]
            high_end, low_level = data_edges[base + 1]

            if (
                high_level != 1
                or low_level != 0
            ):
                self._invalid_frame("invalid edge sequence")
                return

            high_us = high_end - high_start

            if is_final_bit and base + 2 >= len(data_edges):

                bit = decode_final_bit(high_us)

                if bit is None:

                    self._invalid_frame(
                        f"invalid final bit timing: "
                        f"HIGH={high_us}us"
                    )

                    return

                bits.append(bit)
                continue

            low_end, next_level = data_edges[base + 2]

            if next_level != 1:
                self._invalid_frame("invalid edge sequence")
                return

            low_us = low_end - high_end

            bit = decode_bit(
                high_us,
                low_us
            )

            if bit is None:

                self._invalid_frame(
                    f"invalid bit timing: "
                    f"HIGH={high_us}us "
                    f"LOW={low_us}us"
                )

                return

            bits.append(bit)

        # ====================================================
        # Valid 24-bit frame
        # ====================================================

        address = 0

        for bit in bits[:20]:
            address = (address << 1) | bit

        key = 0

        for bit in bits[20:24]:
            key = (key << 1) | bit

        bit_string = "".join(
            str(bit) for bit in bits
        )

        debug("")
        debug("================================")
        debug("1527 FRAME DETECTED")
        debug("================================")
        debug(f"Bits    : {bit_string}")
        debug(f"Address : 0x{address:05X}")
        debug(f"Key     : 0x{key:X}")
        debug(f"Key bin : {key:04b}")
        debug("State   : ACTIVE")
        debug("================================")

        # ====================================================
        # ACTIVE callback
        # ====================================================

        self.active = True

        self.state_callback(
            True,
            address,
            key
        )

        # ====================================================
        # The 1527 frame is now complete.
        #
        # Because your transmitter does NOT continuously
        # transmit while being held, the logical state
        # immediately returns to INACTIVE after this frame.
        # ====================================================

        self.active = False

        debug("[STATE] INACTIVE")

        self.state_callback(
            False,
            None,
            None
        )

        self._reset_frame()

    # ========================================================
    # Invalid frame
    # ========================================================

    def _invalid_frame(self, reason):

        debug(
            f"[INVALID] {reason}"
        )

        self._reset_frame()

    # ========================================================
    # Reset frame decoder
    # ========================================================

    def _reset_frame(self):

        self.collecting = False
        self.edges = []

    # ========================================================
    # Cleanup
    # ========================================================

    def cancel(self):

        if self.gpio_callback:
            self.gpio_callback.cancel()


# ============================================================
# YOUR BUSINESS CALLBACK
# ============================================================

active_cb = None

def on_1527_state(active, address=None, key=None):
    """
    这里放你的业务逻辑。

    active=True:
        检测到一个完整、有效的1527数据帧。

    active=False:
        该1527数据帧已经结束。

    当active=True时：
        address = 20-bit transmitter address
        key     = 4-bit key value
    """

    if active:
        print(
            f"[CALLBACK] 1527 ACTIVE "
            f"Address=0x{address:05X} "
            f"Key=0x{key:X}"
        )
        if active_cb:
            active_cb()
        # ==========================================
        # 在这里写：
        # 检测到1527之后的业务逻辑
        # ==========================================

    else:
        print("[CALLBACK] 1527 INACTIVE")

        # ==========================================
        # 在这里写：
        # 没有1527之后的业务逻辑
        # ==========================================

def create_wakeup_by_button(callback):
    global active_cb
    active_cb = callback
    thread = threading.Thread(target=main)
    return thread

# ============================================================
# Main
# ============================================================

def main():

    print("================================")
    print(" Raspberry Pi 5")
    print(" 1527 Receiver")
    print("================================")
    print()
    print(f"OUT1 -> GPIO{DATA_GPIO}")
    print()
    print("Waiting for 1527 data...")
    print("Ctrl+C to exit.")
    print()

    # --------------------------------------------------------
    # Open GPIO chip
    # --------------------------------------------------------

    chip = lgpio.gpiochip_open(0)

    receiver = None

    try:

        # ----------------------------------------------------
        # OUT1 input
        # ----------------------------------------------------

        lgpio.gpio_claim_alert(
            chip,
            DATA_GPIO,
            lgpio.BOTH_EDGES,
            lgpio.SET_PULL_DOWN
        )

        # ----------------------------------------------------
        # Create receiver
        # ----------------------------------------------------

        receiver = Receiver1527(
            chip,
            DATA_GPIO,
            on_1527_state
        )

        # ----------------------------------------------------
        # Main application loop
        # ----------------------------------------------------

        while True:

            time.sleep(1)

    except KeyboardInterrupt:

        print()
        print("Stopping...")

    finally:

        if receiver:

            try:
                receiver.cancel()
            except Exception:
                pass

        try:
            lgpio.gpiochip_close(chip)
        except Exception:
            pass

        print("GPIO released.")


# ============================================================
# Entry
# ============================================================

if __name__ == "__main__":
    main()