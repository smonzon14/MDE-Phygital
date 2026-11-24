MDE Capture v4 — TRUE one-button launcher

This version corrects the architecture:
- MDE Capture starts the pressure server.
- It verifies/installs the one-button hook into the CineRemote SOURCE checkout.
- It kills the ordinary packaged CineRemote app so you cannot accidentally use the unlinked controller.
- It launches ONLY the patched CineRemote source.
- CineRemote Record all starts pressure first, then both iPhones.
- CineRemote Stop all sends camera stops, then closes the pressure session.

ONE-TIME INSTALL
1. Quit all CineRemote windows and run Stop MDE Capture.app.
2. Copy session_server.py and original_viewer.html to:
   /Users/you/MDE/phygital/MDE-Phygital-main/tools/cineremote_sync
3. Replace your old MDE Capture.app and Stop MDE Capture.app with these v4 apps.
4. Keep your existing cineremote_onebutton_source folder in tools/cineremote_sync.

NORMAL USE
1. Plug ESP32-S3 in.
2. Open Blackmagic Camera on both iPhones in Remote Camera mode.
3. Double-click MDE Capture.app ONCE.
4. Wait for pressure page: green LIVE.
5. The CineRemote window that opens is the patched one. Connect both iPhones.
6. Click Record all. Pressure should switch automatically to active recording.
7. Click Stop all. Pressure should stop automatically about 1 s later.

The web Start/Stop buttons are MANUAL FALLBACK ONLY.
If MDE Capture cannot verify the CineRemote patch, it aborts instead of launching an unlinked system.

Log:
/Users/you/MDE/phygital/MDE-Phygital-main/tools/cineremote_sync/logs/mde_capture.log
