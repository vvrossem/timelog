#!/bin/sh
# installs the timelog desktop app for the current user: a launcher in ~/.local/bin, the desktop entry and the icon.
# `--autostart` also starts it at login (no window, only the notifications); the app's Settings section does the same.
set -e
here=$(cd "$(dirname "$0")" && pwd)
id=io.github.vvrossem.Timelog
mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
ln -sf "$here/timelog_app.py" ~/.local/bin/timelog-app
chmod +x "$here/timelog_app.py"
cp "$here/data/$id.svg" ~/.local/share/icons/hicolor/scalable/apps/
sed "s|@EXEC@|$HOME/.local/bin/timelog-app|" "$here/data/$id.desktop" > ~/.local/share/applications/$id.desktop
if [ "$1" = "--autostart" ]; then
  mkdir -p ~/.config/autostart
  sed "s|@EXEC@|$HOME/.local/bin/timelog-app --background|; s|^Name=timelog|Name=timelog (notifications)|" "$here/data/$id.desktop" > ~/.config/autostart/$id.desktop
  printf 'X-GNOME-Autostart-enabled=true\nX-GNOME-Autostart-Delay=10\nNoDisplay=true\n' >> ~/.config/autostart/$id.desktop
fi
update-desktop-database ~/.local/share/applications 2>/dev/null || true
gtk-update-icon-cache -q ~/.local/share/icons/hicolor 2>/dev/null || true
echo "installed: ~/.local/bin/timelog-app and the launcher 'timelog'"
