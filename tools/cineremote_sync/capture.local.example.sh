# Per-machine settings for MDE Capture.app. Copy to capture.local.sh (gitignored) and edit.

# Exact Bluetooth name of the heart-rate strap to record (WHOOP: "WHOOP <serial>", shown in the WHOOP app).
# Turn on Broadcast Heart Rate in the WHOOP app. Leave empty to record without heart rate.
HR_NAME=""

# The mat's serial port. Leave empty to pick it automatically (the ESP32-S3's /dev/cu.usbmodem*).
SERIAL_PORT=""

# The iPhones need nothing here: pair them once in the dashboard (password, then camA / camB). Their
# passwords go into the macOS Keychain; the slot assignments into cameras.local.json.
