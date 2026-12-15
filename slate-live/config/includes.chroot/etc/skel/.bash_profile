# Slate: the auto-login on tty1 goes straight into the desktop.
if [ -z "$WAYLAND_DISPLAY" ] && [ "$(tty)" = "/dev/tty1" ]; then
  exec /usr/local/bin/slate-session
fi
