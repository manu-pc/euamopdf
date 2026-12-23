#!/bin/sh
# Instala la versión portátil solo para este usuario, sin permisos de administrador.
# Para desinstalar: ./instalar.sh --quitar
set -eu
here=$(cd "$(dirname "$0")" && pwd)
data=${XDG_DATA_HOME:-$HOME/.local/share}
app=$data/euamopdf-app
bin=$HOME/.local/bin
case "${1:-}" in
--quitar)
  rm -rf "$app"
  rm -f "$bin/euamopdf" "$data/applications/euamopdf.desktop" "$data/icons/hicolor/256x256/apps/euamopdf.png"
  echo "euamopdf desinstalado."
  ;;
"")
  if [ "$here" = "$app" ]; then echo "Ya está instalado aquí."; exit 1; fi
  mkdir -p "$bin" "$data/applications" "$data/icons/hicolor/256x256/apps"
  rm -rf "$app"
  cp -a "$here" "$app"
  ln -sf "$app/euamopdf" "$bin/euamopdf"
  cp "$here/icon.png" "$data/icons/hicolor/256x256/apps/euamopdf.png"
  sed "s|^Exec=.*|Exec=\"$app/euamopdf\" %F|" "$here/euamopdf.desktop" > "$data/applications/euamopdf.desktop"
  echo "euamopdf instalado. Lo encontrarás en el menú de aplicaciones."
  ;;
*) echo "Uso: $0 [--quitar]"; exit 2 ;;
esac
command -v update-desktop-database >/dev/null && update-desktop-database -q "$data/applications" || true
