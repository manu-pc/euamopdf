# euamopdf

Editor de PDF de escritorio para Linux que funciona **completamente sin conexión**: tus documentos no salen del equipo.

En desarrollo. Por ahora permite:

- ver, combinar, dividir, reordenar, girar, duplicar, eliminar y extraer páginas;
- numerar páginas, poner encabezado y pie, y marca de agua;
- rellenar formularios, resaltar, subrayar, tachar, poner notas, escribir, dibujar y firmar con una imagen;
- proteger con contraseña;
- abrir imágenes y documentos de oficina (estos, con LibreOffice instalado) como PDF;
- exportar a imágenes, a Word y a PDF comprimido o aplanado.

El resto del plan está en [PLAN.md](PLAN.md).

## Ejecutar

Necesita [uv](https://docs.astral.sh/uv/) y, en X11, la librería `libxcb-cursor0`.

```
uv run euamopdf [fichero.pdf ...]
```

## Pruebas

```
uv run pytest
```

## Licencia

AGPL-3.0-or-later.
