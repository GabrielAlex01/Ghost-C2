"""
RP2040 BadUSB Boot - Phase 2
Enables USB HID keyboard + keeps CIRCUITPY drive visible
(drive must be accessible so stealer_v3.py can be found and run)
"""
import usb_hid

# Enable keyboard HID device
usb_hid.enable((usb_hid.Device.KEYBOARD,))
