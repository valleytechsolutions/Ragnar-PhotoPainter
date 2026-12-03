#!/usr/bin/env python3
# photopainter_buttons.py
"""
The two keys on the Waveshare RPi Zero PhotoPainter board, as Ragnar input.

    KEY1 (BCM 5)   short press: refresh the panel now
    KEY2 (BCM 6)   short press: next screen     hold: back to the dashboard

The pins come from the board schematic (nets KEY1 and KEY2 on header pins 29
and 31). They can be changed with the config keys photopainter_key1_gpio and
photopainter_key2_gpio (-1 turns a key off), or all keys can be switched off
with photopainter_keys_enabled = false.

The keys are read as inputs with the Pi's internal pull-up (pressed = pulled
to ground), so a wrong pin number can never drive anything. A key that reads
"pressed" for its whole first two seconds is treated as not being a key and is
left alone, so a miswired or reassigned pin cannot flood Ragnar with presses.

Test from a shell (stop Ragnar first, it holds the pins):

    sudo systemctl stop ragnar
    python3 photopainter_buttons.py          # prints each press, Ctrl+C to quit
"""

import logging
import threading
import time
from collections import deque

logger = logging.getLogger(__name__)

DEFAULT_KEY1_GPIO = 5
DEFAULT_KEY2_GPIO = 6
LONG_PRESS_S = 1.2
BOUNCE_S = 0.05
STUCK_CHECK_S = 2.0

# Events posted by the keys
KEY1 = "key1"
KEY2 = "key2"
KEY1_LONG = "key1_long"
KEY2_LONG = "key2_long"


class PhotoPainterKeys:
    """Watches KEY1/KEY2 and queues 'key1', 'key2', 'key1_long', 'key2_long'."""

    def __init__(self, key1_gpio=DEFAULT_KEY1_GPIO, key2_gpio=DEFAULT_KEY2_GPIO,
                 long_press_s=LONG_PRESS_S, pull_up=True, button_factory=None):
        self.pins = {KEY1: key1_gpio, KEY2: key2_gpio}
        self.long_press_s = long_press_s
        self.pull_up = pull_up
        self._button_factory = button_factory
        self._buttons = {}
        self._held = set()
        self._events = deque(maxlen=16)
        self._lock = threading.Lock()
        self.event_seq = 0              # increments on every event
        self.available = False

    @classmethod
    def from_config(cls, config):
        def pin(key, default):
            try:
                value = int(config.get(key, default))
            except (TypeError, ValueError):
                value = default
            return value if value >= 0 else None

        pull_up = config.get("photopainter_keys_pull_up", True)
        if isinstance(pull_up, str):            # "false" from a hand-edited config
            pull_up = pull_up.strip().lower() in ("1", "true", "yes", "on")
        return cls(key1_gpio=pin("photopainter_key1_gpio", DEFAULT_KEY1_GPIO),
                   key2_gpio=pin("photopainter_key2_gpio", DEFAULT_KEY2_GPIO),
                   pull_up=bool(pull_up))

    # -- lifecycle ------------------------------------------------------------

    def _make_button(self, pin):
        if self._button_factory is not None:
            return self._button_factory(pin)
        import gpiozero
        return gpiozero.Button(pin, pull_up=self.pull_up, bounce_time=BOUNCE_S,
                               hold_time=self.long_press_s)

    def start(self):
        """Claim the key pins. True when at least one key works."""
        for name, pin in self.pins.items():
            if pin is None:
                continue
            try:
                button = self._make_button(pin)
            except Exception as exc:
                logger.warning(f"PhotoPainter {name.upper()} (GPIO{pin}) unavailable: {exc}")
                continue
            if self._stuck(button):
                logger.warning(f"PhotoPainter {name.upper()} (GPIO{pin}) reads pressed all the "
                               "time - not treating it as a key")
                try:
                    button.close()
                except Exception:
                    pass
                continue
            button.when_pressed = lambda _b=None, n=name: self._pressed(n)
            button.when_held = lambda _b=None, n=name: self._on_held(n)
            button.when_released = lambda _b=None, n=name: self._released(n)
            self._buttons[name] = button
            logger.info(f"PhotoPainter {name.upper()} on GPIO{pin}")
        self.available = bool(self._buttons)
        return self.available

    @staticmethod
    def _stuck(button):
        deadline = time.monotonic() + STUCK_CHECK_S
        while time.monotonic() < deadline:
            if not button.is_pressed:
                return False
            time.sleep(0.05)
        return True

    def active_pins(self):
        """{'key1': pin, ...} for the keys that were claimed and work."""
        return {name: self.pins[name] for name in self._buttons}

    def stop(self):
        for button in self._buttons.values():
            try:
                button.close()
            except Exception:
                pass
        self._buttons.clear()
        self.available = False

    # -- gpiozero callbacks ----------------------------------------------------

    def _pressed(self, name):
        with self._lock:
            self._held.discard(name)

    def _on_held(self, name):
        with self._lock:
            self._held.add(name)
        self._post(f"{name}_long")

    def _released(self, name):
        with self._lock:
            was_held = name in self._held
            self._held.discard(name)
        if not was_held:
            self._post(name)

    def _post(self, event):
        with self._lock:
            self._events.append(event)
            self.event_seq += 1

    # -- consumer --------------------------------------------------------------

    def poll_events(self):
        """All events since the last call, oldest first."""
        with self._lock:
            events = list(self._events)
            self._events.clear()
        return events

    def pending(self):
        with self._lock:
            return bool(self._events)


def main():  # pragma: no cover - interactive hardware test
    import json
    import os
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cfg = {}
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "shared_config.json")
    try:
        with open(path) as f:
            cfg = json.load(f)
    except Exception:
        pass
    keys = PhotoPainterKeys.from_config(cfg)
    if not keys.start():
        print("No PhotoPainter key could be claimed (is Ragnar still running?)")
        return 1
    print("Press KEY1 / KEY2 (hold for a long press). Ctrl+C to quit.")
    try:
        while True:
            for event in keys.poll_events():
                print(event)
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        keys.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
