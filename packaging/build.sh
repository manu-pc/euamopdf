#!/bin/bash
# Crea en dist/ el paquete .deb y una versión portátil .tar.gz.
# Conviene ejecutarlo en el sistema más antiguo que se quiera admitir (Ubuntu 22.04 o Mint 21).
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
uv sync --quiet --frozen
py=.venv/bin/python
version=$($py -c 'import euamopdf; print(euamopdf.__version__)')
arch=$(dpkg --print-architecture)
work=build/paquete
rm -rf "$work" dist/euamopdf
mkdir -p "$work" dist

$py -m PyInstaller --noconfirm --log-level WARN --windowed --name euamopdf --contents-directory lib \
  --distpath dist --workpath build/pyinstaller --specpath build \
  --add-data "$PWD/src/euamopdf/ui/icon.png:euamopdf/ui" --add-data "$PWD/src/euamopdf/ui/manual.md:euamopdf/ui" \
  --collect-data pdf2docx --collect-data docx --collect-data tzdata --copy-metadata euamopdf \
  --exclude-module tkinter --exclude-module matplotlib --exclude-module IPython --exclude-module pytest \
  src/euamopdf/__main__.py
app=dist/euamopdf
# Las librerías básicas de escritorio se toman del sistema: mezclarlas con las de otra versión
# da problemas (GTK, glib...). Van dentro solo las que no suelen venir instaladas.
known=$(ldconfig -p | awk '{print $1}')
for f in "$app"/lib/*.so*; do
  name=$(basename "$f")
  case "$name" in
    libxcb-cursor.*|libxcb-icccm.*|libxcb-image.*|libxcb-keysyms.*|libxcb-render-util.*|libxcb-util.*|libxcb-xkb.*|libxkbcommon-x11.*) ;;
    *) if grep -qxF "$name" <<<"$known"; then rm "$f"; fi ;;
  esac
done
# La aplicación no usa la red.
rm -rf "$app"/lib/PySide6/Qt/plugins/{tls,networkinformation}
cp LICENSE README.md "$app/"
$py packaging/licenses.py "$app/licencias"

# --- portátil ---
mkdir -p "$work/portatil"
cp -al "$app" "$work/portatil/euamopdf"
cp packaging/euamopdf.desktop packaging/instalar.sh src/euamopdf/ui/icon.png "$work/portatil/euamopdf/"
tar -C "$work/portatil" --owner=0 --group=0 -czf "dist/euamopdf-$version-linux-$arch.tar.gz" euamopdf &

# --- .deb ---
root=$work/deb
mkdir -p "$root"/{DEBIAN,opt,usr/bin,usr/share/applications,usr/share/doc/euamopdf,usr/share/icons/hicolor/{256x256,scalable}/apps}
cp -a "$app" "$root/opt/euamopdf"
ln -s /opt/euamopdf/euamopdf "$root/usr/bin/euamopdf"
cp packaging/euamopdf.desktop "$root/usr/share/applications/"
cp src/euamopdf/ui/icon.png "$root/usr/share/icons/hicolor/256x256/apps/euamopdf.png"
cp src/euamopdf/ui/icon.svg "$root/usr/share/icons/hicolor/scalable/apps/euamopdf.svg"
cat > "$root/usr/share/doc/euamopdf/copyright" <<EOF
euamopdf - https://github.com/manu-pc/euamopdf
Licencia: AGPL-3.0-or-later. Texto completo en /opt/euamopdf/LICENSE
Licencias de las librerías incluidas: /opt/euamopdf/licencias
EOF
find "$root" -type d -exec chmod 755 {} +
chmod -R u+w,go+rX,go-w "$root"
cat > "$root/DEBIAN/control" <<EOF
Package: euamopdf
Version: $version
Architecture: $arch
Maintainer: manu-pc <manu-pc@users.noreply.github.com>
Installed-Size: $(du -sk "$root" | cut -f1)
Section: text
Priority: optional
Homepage: https://github.com/manu-pc/euamopdf
Depends: $(tr '\n' ' ' < packaging/depends)
Recommends: libcups2 | libcups2t64, libgtk-3-0 | libgtk-3-0t64, tesseract-ocr, tesseract-ocr-spa
Suggests: tesseract-ocr-glg, libreoffice, ghostscript
Description: Editor de PDF que funciona sin conexión
 Combina, divide, edita, censura, firma y convierte documentos PDF.
 Los documentos no salen del equipo.
EOF
dpkg-deb --root-owner-group -Zxz -z6 --build "$root" "dist/euamopdf_${version}_$arch.deb" >/dev/null
wait %1
rm -rf "$work"
ls -lh dist/*.deb dist/*.tar.gz
